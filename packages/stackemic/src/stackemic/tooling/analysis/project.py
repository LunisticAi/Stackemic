from __future__ import annotations

import tokenize
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, Literal, Mapping, cast

from .analysis_rules import run_all_rules
from .config import AnalyzerConfig
from .diagnostic_policy import POLICY, apply_policy
from .import_identity import (
    model_id,
    module_name_for_path,
    python_import_roots,
)
from .metadata_resolver import (
    MetadataResolver,
    MetadataResolveResult,
    MetadataResolverProtocol,
)
from .metadata_types import MetadataDiagnostic, MetadataSnapshot
from .reconciled_types import ProjectAnalysis, ProjectBatchAnalysis
from .reconciler import (
    reconcile_source_metadata,
    reconcile_source_without_metadata,
)
from .source_index import index_source
from .types import (
    RelatedLocation,
    SourceIndex,
    SourceRange,
    StackemicDiagnostic,
    empty_document_facts,
)


def _normalize_path(path: str | Path) -> Path:
    return path if isinstance(path, Path) else Path(path)


class ProjectAnalyzer:
    def __init__(
        self,
        config: AnalyzerConfig,
        *,
        resolver: MetadataResolverProtocol | None = None,
    ) -> None:
        self.config = config
        self._resolver = resolver or MetadataResolver(config)
        self._import_roots = python_import_roots(config)
        self._metadata_result: MetadataResolveResult | None = None
        # The last result after validation against the analyzed files.
        self._validated_result: MetadataResolveResult | None = None

    def invalidate_metadata(self) -> None:
        self._metadata_result = None
        self._validated_result = None

    def _with_related(
        self, diagnostic: StackemicDiagnostic, metadata: MetadataSnapshot | None
    ) -> StackemicDiagnostic:
        """Point a Stack that the app does not serve at the app's `stacks=[...]`."""
        if diagnostic.code != "STACKEMIC_METADATA_MODEL_MISSING" or metadata is None:
            return diagnostic
        location = self._stacks_location(metadata.source.module)
        if location is None:
            return diagnostic
        return replace(diagnostic, related=(location,))

    def _stacks_location(self, module: str | None) -> RelatedLocation | None:
        if not module:
            return None
        relative = Path(*module.split(".")).with_suffix(".py")
        for root in self._import_roots:
            candidate = root / relative
            if not candidate.is_file():
                continue
            try:
                index = index_source(candidate, candidate.read_text(encoding="utf-8"))
            except (OSError, SyntaxError):
                return None
            for app_call in index.app_calls:
                stacks = app_call.stacks_range
                if stacks is None or stacks.start_line != stacks.end_line:
                    continue
                bracket = stacks.end_col - 1
                return RelatedLocation(
                    path=candidate.resolve(),
                    range=SourceRange(
                        path=candidate.resolve(),
                        start_line=stacks.end_line,
                        start_col=bracket,
                        end_line=stacks.end_line,
                        end_col=bracket,
                    ),
                    message="stacks=[...] of the app"
                    if app_call.stacks
                    else "stacks=[] of the app",
                )
        return None

    def graph_state(self) -> GraphState:
        """Whether the app graph is loaded, for the editor status."""
        result = self._validated_result
        if result is None or _metadata_is_unconfigured(result):
            return GraphState(state="none", message="No Stackemic app is configured or found.")
        if result.status == "valid" and result.metadata is not None:
            return GraphState(
                state="loaded",
                message="The app graph is loaded.",
                application=result.metadata.application_id,
            )
        first = result.diagnostics[0] if result.diagnostics else None
        return GraphState(
            state="not_loaded",
            message=getattr(first, "message", None) or "The app graph did not load.",
            code=_code(first) if first is not None else None,
        )

    def analyze_source(self, path: Path | str, source: str) -> ProjectAnalysis:
        doc_path = _normalize_path(path)
        batch = self.analyze_files((doc_path,), source_overlays={doc_path: source})
        analysis = batch.analysis_for(doc_path)
        if not batch.project_diagnostics:
            return analysis
        return ProjectAnalysis(
            source=analysis.source,
            metadata=analysis.metadata,
            document=analysis.document,
            diagnostics=analysis.diagnostics + batch.project_diagnostics,
            metadata_snapshot=analysis.metadata_snapshot,
        )

    def analyze_file(self, path: Path | str) -> ProjectAnalysis:
        path_obj = _normalize_path(path)
        batch = self.analyze_files((path_obj,))
        analysis = batch.analysis_for(path_obj)
        if not batch.project_diagnostics:
            return analysis
        return ProjectAnalysis(
            source=analysis.source,
            metadata=analysis.metadata,
            document=analysis.document,
            diagnostics=analysis.diagnostics + batch.project_diagnostics,
            metadata_snapshot=analysis.metadata_snapshot,
        )

    def analyze_files(
        self,
        paths: Iterable[Path | str],
        *,
        source_overlays: Mapping[Path, str] | None = None,
    ) -> ProjectBatchAnalysis:
        normalized_paths = tuple(dict.fromkeys(_normalize_path(path) for path in paths))
        if not normalized_paths:
            return ProjectBatchAnalysis(analyses=())

        overlays = {
            _normalize_path(path): source for path, source in (source_overlays or {}).items()
        }
        if self._metadata_result is None:
            self._metadata_result = self._resolver.resolve()
        metadata_result = self._metadata_result
        metadata_result = _validate_metadata_result(
            metadata_result,
            paths=normalized_paths,
            overlays=overlays,
            import_roots=self._import_roots,
        )
        self._validated_result = metadata_result
        metadata_trusted = (
            metadata_result.status == "valid" and metadata_result.metadata is not None
        )
        metadata = metadata_result.metadata if metadata_trusted else None
        reported = () if _metadata_is_unconfigured(metadata_result) else metadata_result.diagnostics
        graph_problems = tuple(
            entry for entry in reported if POLICY[_code(entry)].category == "graph"
        )
        analyses = tuple(
            self._analyze_path(
                path,
                source=(
                    overlays[path]
                    if path in overlays
                    else path.read_text(encoding="utf-8")
                    if path.is_file()
                    else None
                ),
                metadata=metadata,
                metadata_trusted=metadata_trusted,
                unsaved=path in overlays and _differs_from_disk(path, overlays[path]),
                graph_problems=graph_problems,
            )
            for path in normalized_paths
        )
        project_diagnostics = (
            ()
            if metadata is None and all(not path.is_file() for path in normalized_paths)
            else _normalize_metadata_diagnostics(
                tuple(entry for entry in reported if entry not in graph_problems)
            )
        )
        return ProjectBatchAnalysis(
            analyses=analyses,
            project_diagnostics=project_diagnostics,
        )

    def _analyze_path(
        self,
        path: Path,
        *,
        source: str | None,
        metadata: MetadataSnapshot | None,
        metadata_trusted: bool,
        unsaved: bool = False,
        graph_problems: tuple[MetadataDiagnostic | StackemicDiagnostic, ...] = (),
    ) -> ProjectAnalysis:
        if source is None:
            index = empty_document_facts(path)
        else:
            try:
                index = index_source(path, source)
            except SyntaxError as exc:
                return _parse_error_analysis(path, exc)

        document = (
            reconcile_source_metadata(
                index,
                metadata,
                source_module=module_name_for_path(
                    path,
                    self._import_roots,
                ),
            )
            if metadata_trusted
            else reconcile_source_without_metadata(
                index,
                source_module=module_name_for_path(
                    path,
                    self._import_roots,
                ),
            )
        )
        diagnostics = tuple(
            self._with_related(diagnostic, metadata)
            for diagnostic in apply_policy(
                [
                    *run_all_rules(document, metadata_trusted=metadata_trusted),
                    *_place_graph_problems(graph_problems, index, path, source or ""),
                ],
                unsaved=unsaved,
            )
        )
        return ProjectAnalysis(
            source=index,
            metadata=metadata,
            document=document,
            diagnostics=diagnostics,
            metadata_snapshot=metadata,
        )


def _metadata_is_unconfigured(metadata_result: MetadataResolveResult) -> bool:
    return (
        metadata_result.status == "unavailable"
        and metadata_result.provenance == "none"
        and metadata_result.metadata is None
    )


def _parse_error_analysis(path: Path, exc: SyntaxError) -> ProjectAnalysis:
    line = exc.lineno or 1
    # Python counts characters from 1, and may point after the end of the line.
    text = (exc.text or "").rstrip("\r\n")
    start = max(min((exc.offset or 1) - 1, len(text) - 1), 0)
    parse_error = StackemicDiagnostic(
        code="STACKEMIC_PARSE_ERROR",
        message=str(exc),
        severity="error",
        range=SourceRange(
            path=path,
            start_line=line,
            start_col=len(text[:start].encode("utf-8")),
            end_line=line,
            end_col=len(text[: start + 1].encode("utf-8")),
        ),
    )
    empty_document = empty_document_facts(path)
    document = reconcile_source_metadata(
        empty_document,
        None,
        source_module=None,
    )
    return ProjectAnalysis(
        source=empty_document,
        metadata=None,
        document=document,
        diagnostics=(parse_error,),
        metadata_snapshot=None,
    )


def _validate_metadata_result(
    metadata_result: MetadataResolveResult,
    *,
    paths: tuple[Path, ...],
    overlays: Mapping[Path, str],
    import_roots: tuple[Path, ...],
) -> MetadataResolveResult:
    metadata = metadata_result.metadata
    if metadata_result.status != "valid" or metadata is None:
        return metadata_result

    if not _metadata_matches_sources(
        metadata,
        paths=paths,
        overlays=overlays,
        import_roots=import_roots,
    ):
        return MetadataResolveResult(
            status="application_mismatch",
            diagnostics=(
                MetadataDiagnostic(
                    code="STACKEMIC_METADATA_APPLICATION_MISMATCH",
                    message="metadata snapshot does not belong to the analyzed application",
                ),
            ),
            metadata=None,
            provenance=metadata_result.provenance,
        )
    return metadata_result


def _metadata_matches_sources(
    metadata: MetadataSnapshot,
    *,
    paths: tuple[Path, ...],
    overlays: Mapping[Path, str],
    import_roots: tuple[Path, ...],
) -> bool:
    source_model_ids: set[str] = set()
    for path in paths:
        try:
            source = (
                overlays[path]
                if path in overlays
                else path.read_text(encoding="utf-8")
                if path.is_file()
                else None
            )
            if source is None:
                continue
            index = index_source(path, source)
        except (OSError, SyntaxError):
            continue
        module = module_name_for_path(path, import_roots)
        for source_model in index.models:
            source_model_id = model_id(module, source_model.name)
            if source_model_id is None:
                return False
            source_model_ids.add(source_model_id)

    if not source_model_ids:
        return True

    metadata_model_ids = {
        key
        for key, metadata_model in metadata.models.items()
        if key == model_id(metadata_model.module, metadata_model.name)
    }
    # A file belongs to the loaded app when at least one of its models is in the app, or when
    # it is in the package of the app; models that the app does not serve yet are then drift,
    # not another application.
    if source_model_ids & metadata_model_ids:
        return True
    package, _, _ = str(metadata.source.module or "").rpartition(".")
    return bool(package) and all(
        source_model_id.startswith(f"{package}.") for source_model_id in source_model_ids
    )


@dataclass(frozen=True)
class GraphState:
    state: Literal["loaded", "not_loaded", "none"]
    message: str
    application: str | None = None
    code: str | None = None


def _code(entry: MetadataDiagnostic | StackemicDiagnostic | object) -> str:
    return str(getattr(entry, "code", "STACKEMIC_METADATA_CONFIG_INVALID"))


def _differs_from_disk(path: Path, source: str) -> bool:
    try:
        with tokenize.open(path) as file:  # The file can declare another encoding.
            saved = file.read()
    except (OSError, SyntaxError, LookupError, UnicodeError):
        return True
    return saved != source.replace("\r\n", "\n").replace("\r", "\n")


def _place_graph_problems(
    problems: tuple[MetadataDiagnostic | StackemicDiagnostic, ...],
    index: SourceIndex,
    path: Path,
    source: str,
) -> list[StackemicDiagnostic]:
    """Each graph problem appears on the `Stackemic(...)` call and on the failing line."""
    placed: list[StackemicDiagnostic] = []
    lines = source.splitlines()
    for problem in problems:
        # Metadata problems only carry these three severities.
        severity = cast(Literal["error", "warning", "info"], getattr(problem, "severity", "error"))
        for app_call in index.app_calls:
            placed.append(
                StackemicDiagnostic(
                    code=problem.code,
                    message=problem.message,
                    severity=severity,
                    range=app_call.name_range,
                )
            )
        location = getattr(problem, "location", None)
        if location is not None and Path(location[0]).resolve() == path.resolve():
            line = location[1]
            text = lines[line - 1] if 0 < line <= len(lines) else ""
            indent = len(text) - len(text.lstrip())
            placed.append(
                StackemicDiagnostic(
                    code=problem.code,
                    message=problem.message,
                    severity=severity,
                    range=SourceRange(
                        path=path,
                        start_line=line,
                        start_col=indent,
                        end_line=line,
                        end_col=len(text.encode("utf-8")),
                    ),
                )
            )
    return placed


def _normalize_metadata_diagnostics(
    entries: tuple[MetadataDiagnostic | StackemicDiagnostic | object, ...],
) -> tuple[StackemicDiagnostic, ...]:
    """Resolver problems that are not graph state, such as an invalid plugin manifest."""
    return tuple(
        StackemicDiagnostic(
            code=_code(entry),
            message=str(getattr(entry, "message", entry)),
            severity=getattr(entry, "severity", "error"),
            range=SourceRange(path=Path("."), start_line=1, start_col=0, end_line=1, end_col=1),
        )
        for entry in entries
    )
