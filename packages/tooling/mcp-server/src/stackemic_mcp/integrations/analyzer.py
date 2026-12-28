"""Filesystem-confined Stackemic project analysis integration."""

from __future__ import annotations

import hashlib
import io
import threading
import tokenize
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from stackemic.tooling.analysis import AnalyzerConfig, RepositoryAnalyzer
from stackemic.tooling.analysis.reconciled_types import ProjectBatchAnalysis
from stackemic.tooling.analysis.source_types import SourceRange
from stackemic.tooling.analysis.types import StackemicDiagnostic

from ..domains.project.contracts import GraphKind, ProjectResult
from .source_tree import walk_source

_METADATA_ABSENCE_CODES = {"STACKEMIC_METADATA_SOURCE_MISSING"}
_GRAPH_KINDS: tuple[GraphKind, ...] = (
    "applications",
    "models",
    "endpoints",
    "stacks",
    "plugins",
    "diagnostics",
    "evidence",
)
_SNAPSHOT_CACHE_SIZE = 8
_SNAPSHOT_READ_ATTEMPTS = 3


@dataclass(frozen=True)
class _ProjectSnapshot:
    files: tuple[Path, ...]
    applications: tuple[dict[str, object], ...]
    graph: dict[str, object]
    diagnostics: tuple[dict[str, object], ...]
    evidence: tuple[dict[str, object], ...]
    revision: str


class ProjectService:
    """Analyze files inside one immutable project boundary."""

    def __init__(
        self,
        project_root: Path | str,
        *,
        project_id: str | None = None,
        project_name: str | None = None,
    ) -> None:
        root = Path(project_root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"Stackemic MCP project root is not a directory: {root}")
        self.root = root
        self.project_id = project_id
        self.project_name = project_name
        self._analyzer = RepositoryAnalyzer(AnalyzerConfig(project_root=root))
        self._snapshot_cache: OrderedDict[tuple[tuple[Path, ...], str], _ProjectSnapshot] = (
            OrderedDict()
        )
        self._snapshot_cache_lock = threading.RLock()

    def inspect(self, *, paths: Sequence[str] | None = None) -> ProjectResult:
        snapshot = self._snapshot(paths)
        errors = sum(item["severity"] == "error" for item in snapshot.diagnostics)
        warnings = sum(item["severity"] == "warning" for item in snapshot.diagnostics)
        graph = snapshot.graph
        return {
            "ok": errors == 0,
            "project": self._project(snapshot),
            "summary": {
                "applications": len(snapshot.applications),
                "diagnostics": len(snapshot.diagnostics),
                "endpoints": len(_list_value(graph, "endpoints")),
                "errors": errors,
                "files": len(snapshot.files),
                "models": len(_list_value(graph, "models")),
                "plugins": len(_list_value(graph, "plugins")),
                "stacks": len(_list_value(graph, "stacks")),
                "warnings": warnings,
            },
            "applications": list(snapshot.applications),
            "graph": graph,
            "diagnostics": list(snapshot.diagnostics),
            "evidence": list(snapshot.evidence),
        }

    def validate(self, *, paths: Sequence[str] | None = None) -> ProjectResult:
        result = self.inspect(paths=paths)
        valid = not any(
            diagnostic.get("severity") == "error"
            for diagnostic in _dict_list(result.get("diagnostics"))
        )
        return {**result, "ok": valid, "valid": valid}

    def explain_endpoint(
        self,
        endpoint_id: str,
        *,
        paths: Sequence[str] | None = None,
    ) -> ProjectResult:
        snapshot = self._snapshot(paths)
        endpoints = _dict_list(snapshot.graph.get("endpoints"))
        matches = [item for item in endpoints if item.get("id") == endpoint_id] or [
            item for item in endpoints if f"{item.get('owner')}.{item.get('method')}" == endpoint_id
        ]
        if not matches:
            return self._endpoint_failure(
                "STACKEMIC_MCP_ENDPOINT_NOT_FOUND",
                f"Endpoint '{endpoint_id}' was not found in the project graph.",
                snapshot,
            )
        if len(matches) > 1:
            ids = ", ".join(str(item.get("id")) for item in matches)
            return self._endpoint_failure(
                "STACKEMIC_MCP_ENDPOINT_AMBIGUOUS",
                f"'{endpoint_id}' names {len(matches)} endpoints. Use one of these IDs: {ids}.",
                snapshot,
            )
        endpoint = matches[0]
        evidence = [
            item
            for item in snapshot.evidence
            if item.get("symbol") == endpoint["id"] and item.get("path") == endpoint.get("path")
        ]
        return {
            "ok": True,
            "project": self._project(snapshot),
            "endpoint": endpoint,
            "diagnostics": list(snapshot.diagnostics),
            "evidence": evidence,
        }

    def graph(self) -> ProjectResult:
        return self.inspect()

    def graph_manifest(self, paths: Sequence[str] | None = None) -> ProjectResult:
        snapshot = self._snapshot(paths)
        counts = self._graph_items(snapshot)
        return {
            "ok": not any(item["severity"] == "error" for item in snapshot.diagnostics),
            "project": self._project(snapshot),
            "counts": {kind: len(counts[kind]) for kind in _GRAPH_KINDS},
            "available_kinds": list(_GRAPH_KINDS),
        }

    def graph_page(
        self,
        kind: GraphKind | str,
        page: int = 1,
        per_page: int = 50,
        query: str | None = None,
        path_prefix: str | None = None,
        revision: str | None = None,
        paths: Sequence[str] | None = None,
    ) -> ProjectResult:
        self._validate_graph_request(kind, page, per_page)
        snapshot = self._snapshot(paths, revision=revision)
        items = self._filtered_items(self._graph_items(snapshot)[kind], query, path_prefix)
        start = (page - 1) * per_page
        pages = (len(items) + per_page - 1) // per_page
        return {
            "ok": not any(item["severity"] == "error" for item in snapshot.diagnostics),
            "project": self._project(snapshot),
            "kind": kind,
            "query": query,
            "items": items[start : start + per_page],
            "pagination": self._pagination(len(items), page, per_page, pages),
        }

    def graph_search(
        self,
        query: str,
        kinds: Sequence[str] | None = None,
        page: int = 1,
        per_page: int = 50,
        path_prefix: str | None = None,
        revision: str | None = None,
        paths: Sequence[str] | None = None,
    ) -> ProjectResult:
        selected = list(_GRAPH_KINDS if kinds is None else kinds)
        for kind in selected:
            self._validate_graph_request(kind, page, per_page)
        snapshot = self._snapshot(paths, revision=revision)
        matches = [
            {**item, "kind": kind}
            for kind in selected
            for item in self._filtered_items(self._graph_items(snapshot)[kind], query, path_prefix)
        ]
        matches.sort(key=lambda item: (str(item.get("path", "")), self._item_id(item)))
        start = (page - 1) * per_page
        pages = (len(matches) + per_page - 1) // per_page
        return {
            "ok": not any(item["severity"] == "error" for item in snapshot.diagnostics),
            "project": self._project(snapshot),
            "kind": None,
            "query": query,
            "items": matches[start : start + per_page],
            "pagination": self._pagination(len(matches), page, per_page, pages),
        }

    def graph_item(
        self,
        kind: GraphKind | str,
        item_id: str,
        revision: str | None = None,
        paths: Sequence[str] | None = None,
    ) -> ProjectResult:
        self._validate_graph_request(kind, 1, 1)
        snapshot = self._snapshot(paths, revision=revision)
        items = [
            item for item in self._graph_items(snapshot)[kind] if self._item_id(item) == item_id
        ]
        if not items:
            return self._graph_not_found(kind, item_id, snapshot)
        item = items[0]
        related_evidence = [
            evidence
            for evidence in snapshot.evidence
            if evidence.get("symbol") == item_id
            or (evidence.get("path") == item.get("path") and kind in {"models", "stacks"})
        ]
        related_diagnostics = [
            diagnostic
            for diagnostic in snapshot.diagnostics
            if diagnostic.get("path") == item.get("path")
        ]
        return {
            "ok": True,
            "project": self._project(snapshot),
            "kind": kind,
            "item_id": item_id,
            "item": item,
            "items": items,
            "evidence": related_evidence,
            "diagnostics": related_diagnostics,
        }

    def _snapshot(
        self, paths: Sequence[str] | None, *, revision: str | None = None
    ) -> _ProjectSnapshot:
        attempts = _SNAPSHOT_READ_ATTEMPTS if paths is None else 1
        for attempt in range(attempts):
            files = self._resolve_files(paths)
            try:
                current_revision, sources, unread = self._source_snapshot(files)
                if revision is not None and revision != current_revision:
                    raise ValueError("stale revision")
                cache_key = (files, current_revision)
                with self._snapshot_cache_lock:
                    cached = self._snapshot_cache.get(cache_key)
                    if cached is not None:
                        self._snapshot_cache.move_to_end(cache_key)
                        return cached
                    batch = self._analyzer.analyze_files(tuple(sources), source_overlays=sources)
                    diagnostics = unread + tuple(
                        self._diagnostic_payload(item)
                        for item in batch.diagnostics
                        if item.code not in _METADATA_ABSENCE_CODES
                    )
                    graph, evidence = self._graph_payload(batch)
                    snapshot = _ProjectSnapshot(
                        files=files,
                        applications=self._applications(files),
                        graph=graph,
                        diagnostics=diagnostics,
                        evidence=evidence,
                        revision=current_revision,
                    )
                    self._snapshot_cache[cache_key] = snapshot
                    self._snapshot_cache.move_to_end(cache_key)
                    while len(self._snapshot_cache) > _SNAPSHOT_CACHE_SIZE:
                        self._snapshot_cache.popitem(last=False)
                    return snapshot
            except FileNotFoundError as exc:
                if attempt + 1 == attempts:
                    raise ValueError("Stackemic MCP source files changed during analysis.") from exc
        raise AssertionError("snapshot retry loop did not return")

    def _graph_items(self, snapshot: _ProjectSnapshot) -> dict[str, list[dict[str, object]]]:
        items: dict[str, list[dict[str, object]]] = {
            "applications": list(snapshot.applications),
            "diagnostics": list(snapshot.diagnostics),
            "evidence": list(snapshot.evidence),
        }
        for kind in ("models", "endpoints", "stacks", "plugins"):
            items[kind] = _dict_list(snapshot.graph.get(kind))
        for kind, values in items.items():
            items[kind] = sorted(
                values, key=lambda item: (str(item.get("path", "")), self._item_id(item))
            )
        return items

    @staticmethod
    def _item_id(item: dict[str, object]) -> str:
        for key in ("id", "name", "symbol", "code"):
            value = item.get(key)
            if value is not None:
                return str(value)
        return ""

    @staticmethod
    def _filtered_items(
        items: list[dict[str, object]], query: str | None, path_prefix: str | None
    ) -> list[dict[str, object]]:
        result = items
        if path_prefix is not None:
            result = [item for item in result if str(item.get("path", "")).startswith(path_prefix)]
        if query:
            needle = query.casefold()
            result = [
                item
                for item in result
                if needle in " ".join(str(value) for value in item.values()).casefold()
            ]
        return result

    @staticmethod
    def _pagination(total: int, page: int, per_page: int, pages: int) -> dict[str, object]:
        return {
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": pages,
            "has_next": page < pages,
            "has_previous": page > 1,
        }

    @staticmethod
    def _validate_graph_request(kind: str, page: int, per_page: int) -> None:
        if kind not in _GRAPH_KINDS:
            raise ValueError(f"unknown graph kind: {kind}")
        if page < 1:
            raise ValueError("page must be >= 1")
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")

    def _project(self, snapshot: _ProjectSnapshot) -> dict[str, str]:
        result: dict[str, str] = {"root": str(self.root), "revision": snapshot.revision}
        if self.project_id is not None:
            result["project_id"] = self.project_id
        if self.project_name is not None:
            result["name"] = self.project_name
        return result

    def _graph_not_found(
        self, kind: str, item_id: str, snapshot: _ProjectSnapshot
    ) -> ProjectResult:
        return {
            "ok": False,
            "project": self._project(snapshot),
            "kind": kind,
            "item_id": item_id,
            "item": None,
            "items": [],
            "evidence": [],
            "diagnostics": [
                {
                    "code": "STACKEMIC_MCP_GRAPH_ITEM_NOT_FOUND",
                    "message": f"Graph item '{item_id}' was not found in kind '{kind}'.",
                    "severity": "error",
                    "source": "stackemic-mcp",
                    "path": None,
                    "range": None,
                    "quick_fix": None,
                }
            ],
        }

    def _resolve_files(self, paths: Sequence[str] | None) -> tuple[Path, ...]:
        explicit = paths is not None
        if paths is None:
            candidates = (
                current / name
                for current, files in walk_source(self.root)
                for name in files
                if name.endswith(".py")
            )
        else:
            candidates = (self.root / path for path in paths)

        resolved: list[Path] = []
        for candidate in candidates:
            path = candidate.expanduser().resolve()
            try:
                path.relative_to(self.root)
            except ValueError as exc:
                if not explicit:
                    continue
                raise ValueError(
                    "Stackemic MCP paths must stay inside the configured project root."
                ) from exc
            if path.suffix != ".py" or not path.is_file():
                if not explicit:
                    continue
                raise ValueError(
                    f"Stackemic MCP source path must be an existing Python file: {path}"
                )
            resolved.append(path)
        return tuple(sorted(dict.fromkeys(resolved), key=lambda item: item.as_posix()))

    def _applications(self, files: Iterable[Path]) -> tuple[dict[str, object], ...]:
        applications: dict[str, dict[str, object]] = {}
        for path in files:
            application = self._analyzer.application_for(path)
            applications.setdefault(
                application.identity,
                {
                    "id": application.identity,
                    "root": self._relative_or_absolute(application.root),
                    "manifest": (
                        self._relative_or_absolute(application.manifest_path)
                        if application.manifest_path is not None
                        else None
                    ),
                },
            )
        return tuple(applications[key] for key in sorted(applications))

    def _graph_payload(
        self,
        batch: ProjectBatchAnalysis,
    ) -> tuple[dict[str, object], tuple[dict[str, object], ...]]:
        models: dict[tuple[str, str], dict[str, object]] = {}
        endpoints: dict[tuple[str, str], dict[str, object]] = {}
        stacks: dict[tuple[str, str], dict[str, object]] = {}
        plugins: dict[tuple[str, str], dict[str, object]] = {}
        evidence: dict[tuple[str, str], dict[str, object]] = {}

        for analysis in batch.analyses:
            relative_path = self._relative_or_absolute(analysis.source.path)
            for model in analysis.document.models:
                model_source = model.source
                if model_source is None:
                    continue
                model_name = model_source.name
                models[(relative_path, model_name)] = {
                    "name": model_name,
                    "path": relative_path,
                    "line": (
                        model_source.range.start_line if model_source.range is not None else None
                    ),
                    "bases": list(model_source.bases),
                    "fields": [field.name for field in model_source.fields],
                    "is_constellation": model_source.is_constellation,
                    "is_stack_surface": model_source.is_stack_surface,
                }
                if model_source.is_stack_surface:
                    stacks[(relative_path, model_name)] = {
                        "name": model_name,
                        "path": relative_path,
                        "line": (
                            model_source.range.start_line
                            if model_source.range is not None
                            else None
                        ),
                        "models": list(model_source.composed_models),
                    }
            for endpoint in analysis.document.endpoints:
                method_source = endpoint.source
                if method_source is None:
                    continue
                owner = endpoint.model_name or method_source.model_name
                endpoint_id = endpoint.metadata_id or f"{owner}.{method_source.name}"
                metadata = endpoint.metadata
                endpoints[(relative_path, endpoint_id)] = {
                    "id": endpoint_id,
                    "owner": owner,
                    "method": method_source.name,
                    "path": relative_path,
                    "line": method_source.range.start_line,
                    "http_method": (
                        metadata.http_method
                        if metadata is not None
                        else _source_http_method(method_source.decorators)
                    ),
                    "route": metadata.path
                    if metadata is not None
                    else _source_route(method_source.decorators),
                    "parameters": list(method_source.args),
                    "return_annotation": method_source.returns,
                }
                evidence[(relative_path, endpoint_id)] = {
                    "path": relative_path,
                    "symbol": endpoint_id,
                    "line": method_source.range.start_line,
                }
            for plugin in analysis.document.plugins:
                plugin_source = plugin.source
                if plugin_source is None:
                    continue
                plugins[(relative_path, plugin_source.name)] = {
                    "name": plugin_source.name,
                    "plugin": plugin_source.plugin_name,
                    "path": relative_path,
                }

        return (
            {
                "models": list(models.values()),
                "endpoints": list(endpoints.values()),
                "stacks": list(stacks.values()),
                "plugins": list(plugins.values()),
            },
            tuple(evidence.values()),
        )

    def _diagnostic_payload(self, diagnostic: StackemicDiagnostic) -> dict[str, object]:
        return {
            "code": diagnostic.code,
            "message": diagnostic.message,
            "severity": diagnostic.severity,
            "source": diagnostic.source,
            "path": self._relative_or_absolute(diagnostic.range.path),
            "range": _range_payload(diagnostic.range),
            "quick_fix": diagnostic.quick_fix,
        }

    def _endpoint_failure(
        self,
        code: str,
        message: str,
        snapshot: _ProjectSnapshot,
    ) -> dict[str, object]:
        return {
            "ok": False,
            "project": self._project(snapshot),
            "diagnostics": [
                {
                    "code": code,
                    "message": message,
                    "severity": "error",
                    "source": "stackemic-mcp",
                    "path": None,
                    "range": None,
                    "quick_fix": None,
                }
            ],
            "evidence": [],
        }

    def _source_snapshot(
        self, files: Iterable[Path]
    ) -> tuple[str, dict[Path, str], tuple[dict[str, object], ...]]:
        """The revision, the text of each file, and a diagnostic for each file without text."""

        digest = hashlib.sha256()
        sources: dict[Path, str] = {}
        unread: list[dict[str, object]] = []
        for path in files:
            try:
                raw = path.read_bytes()
            except FileNotFoundError:
                raise
            except OSError as exc:
                raw = b""
                unread.append(self._unread_diagnostic(path, exc.strerror or str(exc), "warning"))
            else:
                try:
                    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                    sources[path] = raw.decode(encoding)
                except (SyntaxError, LookupError, UnicodeError) as exc:  # Nor can Python read it.
                    unread.append(self._unread_diagnostic(path, str(exc), "error"))
            digest.update(path.relative_to(self.root).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(raw)
            digest.update(b"\0")
        return f"sha256:{digest.hexdigest()}", sources, tuple(unread)

    def _unread_diagnostic(self, path: Path, reason: str, severity: str) -> dict[str, object]:
        return {
            "code": "STACKEMIC_MCP_SOURCE_UNREADABLE",
            "message": f"The analysis left out this file: {reason}",
            "severity": severity,
            "source": "stackemic-mcp",
            "path": self._relative_or_absolute(path),
            "range": {"start_line": 1, "start_col": 1, "end_line": 1, "end_col": 1},
            "quick_fix": None,
        }

    def _relative_or_absolute(self, path: Path) -> str:
        resolved = path.expanduser().resolve()
        try:
            return resolved.relative_to(self.root).as_posix()
        except ValueError:
            return str(resolved)


def _range_payload(source_range: SourceRange) -> dict[str, int]:
    return {
        "start_line": source_range.start_line,
        "start_col": source_range.start_col,
        "end_line": source_range.end_line,
        "end_col": source_range.end_col,
    }


def _source_route(decorators: Sequence[object]) -> str | None:
    for decorator in decorators:
        route = getattr(decorator, "route", None)
        if isinstance(route, str):
            return route
    return None


def _source_http_method(decorators: Sequence[object]) -> str | None:
    for decorator in decorators:
        name = getattr(decorator, "name", None)
        if isinstance(name, str) and name.upper() in {"GET", "POST", "PATCH", "PUT", "DELETE"}:
            return name.upper()
    return None


def _dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _list_value(mapping: dict[str, object], key: str) -> list[object]:
    value = mapping.get(key)
    return value if isinstance(value, list) else []


__all__ = ["ProjectService"]
