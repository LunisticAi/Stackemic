"""Strict metadata resolver wrapper."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from stackemic.runtime.codegen.catalog.cache import (
    existing_project_cache_dir_by_key,
)
from stackemic.runtime.codegen.catalog.projects import loadArtifacts

from .config import AnalyzerConfig
from .import_identity import python_import_roots
from .metadata_types import (
    MetadataArtifacts,
    MetadataDiagnostic,
    MetadataSnapshot,
    MetadataSource,
    metadata_snapshot_from_artifact_v3,
    metadata_snapshot_from_config,
)
from .project_environment import discover_application_export, project_python
from .types import StackemicDiagnostic


@dataclass(frozen=True)
class MetadataResolveResult:
    status: Literal[
        "valid",
        "unavailable",
        "invalid",
        "application_mismatch",
    ]
    diagnostics: tuple[MetadataDiagnostic | StackemicDiagnostic, ...]
    metadata: MetadataSnapshot | None
    provenance: Literal["artifact", "module", "application", "none"]


class MetadataResolverProtocol(Protocol):
    def resolve(self) -> MetadataResolveResult: ...


def _metadata_payload_to_snapshot(
    payload: dict[str, object],
    *,
    project_root: Path,
    metadata_module: str,
    metadata_symbol: str,
    metadata_import_paths: tuple[str, ...],
) -> MetadataSnapshot:
    application = payload.get("application")
    if not isinstance(application, dict):
        raise ValueError("metadata source did not provide application identity")
    application_id = application.get("id")
    application_root_raw = application.get("root")
    if (
        not isinstance(application_id, str)
        or not application_id.strip()
        or not isinstance(application_root_raw, str)
        or not application_root_raw.strip()
    ):
        raise ValueError("metadata source provided invalid application identity")
    application_root = Path(application_root_raw).expanduser().resolve()
    source = MetadataSource(
        module=metadata_module,
        symbol=metadata_symbol,
        import_paths=metadata_import_paths,
    )
    artifacts_payload = payload.get("artifacts", {})
    artifacts = MetadataArtifacts(
        router=_dict_or_empty(artifacts_payload, "router"),
        models=_dict_or_empty(artifacts_payload, "models"),
        openapi=_dict_or_empty(artifacts_payload, "openapi"),
        stacks=_dict_or_empty(artifacts_payload, "stacks"),
        runtime_topology=_dict_or_empty(artifacts_payload, "runtime_topology"),
        client=_dict_or_empty(artifacts_payload, "client"),
        devtools_view=_dict_or_empty(artifacts_payload, "devtools_view"),
    )
    return metadata_snapshot_from_config(
        cast(dict[str, object] | str, payload.get("config", {})),
        project_root=project_root,
        source=source,
        artifacts=artifacts,
        application_id=application_id.strip(),
        application_root=application_root,
    )


def _dict_or_empty(value: object, key: str) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    entry = value.get(key, {})
    if isinstance(entry, dict):
        return entry
    return {}


class MetadataResolver:
    def __init__(self, config: AnalyzerConfig) -> None:
        self.config = config

    def resolve(self) -> MetadataResolveResult:
        metadata_module = self.config.metadata_module
        metadata_symbol = self.config.metadata_symbol
        discovered_application = False
        if not metadata_module:
            discovered = discover_application_export(self.config.project_root)
            if discovered is not None:
                metadata_module, metadata_symbol = discovered
                discovered_application = True
        metadata_import_paths = self.config.metadata_import_paths
        metadata_timeout_ms = self.config.metadata_timeout_ms
        artifacts_path = self.config.metadata_artifacts_path

        artifact_result = self._resolve_from_artifacts()
        if artifact_result is not None:
            return artifact_result

        if not metadata_module:
            diag = MetadataDiagnostic(
                code="STACKEMIC_METADATA_SOURCE_MISSING",
                message="metadata artifacts are unavailable and metadata source module is not configured",
            )
            return MetadataResolveResult(
                status="unavailable",
                diagnostics=(diag,),
                metadata=None,
                provenance="none",
            )

        discovered_python = project_python(self.config.project_root)
        python = self.config.metadata_python or (
            str(discovered_python) if discovered_python is not None else sys.executable
        )
        cmd = [
            python,
            "-m",
            "stackemic.tooling.analysis.metadata_worker",
            "--module",
            str(metadata_module),
            "--symbol",
            metadata_symbol,
            "--project-root",
            str(self.config.project_root),
        ]
        if artifacts_path:
            cmd.extend(["--artifacts-path", str(artifacts_path)])
        import_roots = python_import_roots(self.config)
        for import_root in import_roots:
            cmd.extend(["--import-path", str(import_root)])

        env = os.environ.copy()
        existing_path = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            (
                *(str(path) for path in import_roots),
                *((existing_path,) if existing_path else ()),
            )
        )

        try:
            process = subprocess.run(
                cmd,
                text=True,
                capture_output=True,
                check=False,
                env=env,
                timeout=metadata_timeout_ms / 1000,
            )
        except subprocess.TimeoutExpired:
            return MetadataResolveResult(
                status="unavailable",
                diagnostics=(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_TIMEOUT",
                        message=f"metadata worker exceeded {metadata_timeout_ms} ms deadline",
                        severity="warning",
                    ),
                ),
                metadata=None,
                provenance="module",
            )
        except OSError as exc:
            return MetadataResolveResult(
                status="unavailable",
                diagnostics=(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_WORKER_UNAVAILABLE",
                        message=f"metadata worker unavailable: {exc}",
                        severity="warning",
                    ),
                ),
                metadata=None,
                provenance="module",
            )

        try:
            payload = json.loads(process.stdout.strip() or "{}")
            if not isinstance(payload, dict):
                payload = {}
        except json.JSONDecodeError:
            payload = {}

        if str(payload.get("status", "")) != "ok" or process.returncode != 0:
            stderr_lines = (process.stderr or "").strip().splitlines()
            message = str(
                payload.get("error")
                or (f"metadata worker failed: {stderr_lines[-1]}" if stderr_lines else None)
                or "metadata source missing"
            )
            code = str(payload.get("code") or "STACKEMIC_METADATA_SOURCE_MISSING")
            if code == "STACKEMIC_METADATA_IMPORT_FAILED":
                # Only an import error can come from the environment that the editor selected.
                advice = (
                    ": install the missing dependency there, or set stackemic.metadata.python."
                    if message.startswith(("ModuleNotFoundError", "ImportError"))
                    else "."
                )
                message = (
                    f"The app graph did not load: {message.rstrip('.')}. "
                    f"The editor imports the app with {python}{advice}"
                )
            raw_location = payload.get("location")
            location = (
                (str(raw_location[0]), int(raw_location[1]))
                if isinstance(raw_location, list) and len(raw_location) == 2
                else None
            )
            # A discovered application is loaded on a best-effort basis: its failure
            # explains the missing graph without making the source invalid.
            return MetadataResolveResult(
                status=_failure_status(code),
                diagnostics=(
                    MetadataDiagnostic(
                        code=code,
                        message=message,
                        severity="warning" if discovered_application else "error",
                        location=location,
                    ),
                ),
                metadata=None,
                provenance="module",
            )

        try:
            snapshot = _metadata_payload_to_snapshot(
                payload,
                project_root=self.config.project_root,
                metadata_module=str(metadata_module),
                metadata_symbol=metadata_symbol,
                metadata_import_paths=metadata_import_paths,
            )
        except (OSError, ValueError) as exc:
            return MetadataResolveResult(
                status="invalid",
                diagnostics=(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_APPLICATION_IDENTITY_INVALID",
                        message=str(exc),
                    ),
                ),
                metadata=None,
                provenance="module",
            )
        mismatch = self._application_mismatch(snapshot, provenance="module")
        if mismatch is not None:
            return mismatch
        if snapshot.diagnostics:
            return _invalid_snapshot_result(snapshot, provenance="module")
        return MetadataResolveResult(
            status="valid",
            diagnostics=(),
            metadata=snapshot,
            provenance="module",
        )

    def _resolve_from_artifacts(self) -> MetadataResolveResult | None:
        cache_dir, selection_error = self._artifact_cache_dir()
        if selection_error is not None:
            return selection_error
        if cache_dir is None:
            return None
        try:
            is_directory = cache_dir.exists() and cache_dir.is_dir()
        except OSError as exc:
            if self.config.metadata_artifacts_path is None:
                return None
            return self._invalid_artifact_path(cache_dir, str(exc))
        if not is_directory:
            if self.config.metadata_artifacts_path is not None:
                return self._invalid_artifact_path(
                    cache_dir,
                    "must be an existing directory",
                )
            return None
        try:
            payload = loadArtifacts(cache_dir)
        except OSError as exc:
            if self.config.metadata_artifacts_path is None:
                return None
            return self._invalid_artifact_path(cache_dir, str(exc))
        if not isinstance(payload, dict):
            if self.config.metadata_artifacts_path is not None:
                return MetadataResolveResult(
                    status="invalid",
                    diagnostics=(
                        MetadataDiagnostic(
                            code="STACKEMIC_METADATA_ARTIFACT_INVALID",
                            message=f"metadata artifacts directory '{cache_dir}' contains an invalid payload",
                        ),
                    ),
                    metadata=None,
                    provenance="artifact",
                )
            return None

        try:
            snapshot = metadata_snapshot_from_artifact_v3(
                payload,
                source=self._metadata_source(),
            )
        except Exception as exc:  # noqa: BLE001
            return MetadataResolveResult(
                status="invalid",
                diagnostics=(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_ARTIFACT_INVALID", message=str(exc)
                    ),
                ),
                metadata=None,
                provenance="artifact",
            )

        mismatch = self._application_mismatch(
            snapshot,
            provenance="artifact",
        )
        if mismatch is not None:
            return mismatch

        if snapshot.diagnostics:
            return _invalid_snapshot_result(snapshot, provenance="artifact")
        return MetadataResolveResult(
            status="valid",
            diagnostics=(),
            metadata=snapshot,
            provenance="artifact",
        )

    def _artifact_cache_dir(
        self,
    ) -> tuple[Path | None, MetadataResolveResult | None]:
        if self.config.metadata_artifacts_path is not None:
            try:
                return (
                    Path(self.config.metadata_artifacts_path).expanduser().resolve(),
                    None,
                )
            except OSError as exc:
                path = Path(self.config.metadata_artifacts_path).expanduser()
                return None, self._invalid_artifact_path(path, str(exc))

        if self.config.application_id:
            return (
                existing_project_cache_dir_by_key(
                    self.config.application_id,
                ),
                None,
            )

        return None, None

    def _application_mismatch(
        self,
        snapshot: MetadataSnapshot,
        *,
        provenance: Literal["artifact", "module"],
    ) -> MetadataResolveResult | None:
        expected_root = self.config.project_root.expanduser().resolve()
        # An application may keep its runtime root, such as a schema folder, inside
        # the project; a root outside the project belongs to another application.
        root_matches = snapshot.application_root is not None and (
            snapshot.application_root == expected_root
            or expected_root in snapshot.application_root.parents
        )
        identity_matches = (
            self.config.application_id is None
            or snapshot.application_id == self.config.application_id
        )
        if root_matches and identity_matches:
            return None
        return MetadataResolveResult(
            status="application_mismatch",
            diagnostics=(
                MetadataDiagnostic(
                    code="STACKEMIC_METADATA_APPLICATION_MISMATCH",
                    message=(
                        "metadata application identity does not match the analyzed application"
                    ),
                ),
            ),
            metadata=None,
            provenance=provenance,
        )

    @staticmethod
    def _invalid_artifact_path(
        path: Path,
        reason: str,
    ) -> MetadataResolveResult:
        return MetadataResolveResult(
            status="invalid",
            diagnostics=(
                MetadataDiagnostic(
                    code="STACKEMIC_METADATA_ARTIFACT_INVALID",
                    message=f"metadata artifacts path '{path}' {reason}",
                ),
            ),
            metadata=None,
            provenance="artifact",
        )

    def _metadata_source(self) -> MetadataSource:
        return MetadataSource(
            module=self.config.metadata_module,
            symbol=self.config.metadata_symbol,
            import_paths=self.config.metadata_import_paths,
            timeout_ms=self.config.metadata_timeout_ms,
            artifacts_path=self.config.metadata_artifacts_path,
        )


def _invalid_snapshot_result(
    snapshot: MetadataSnapshot,
    *,
    provenance: Literal["artifact", "module"],
) -> MetadataResolveResult:
    messages = "; ".join(dict.fromkeys(diagnostic.message for diagnostic in snapshot.diagnostics))
    return MetadataResolveResult(
        status="invalid",
        diagnostics=(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_CONFIG_INVALID",
                message=f"metadata snapshot is invalid: {messages}",
            ),
        ),
        metadata=None,
        provenance=provenance,
    )


def _failure_status(code: str) -> Literal["unavailable", "invalid"]:
    unavailable_codes = {
        "STACKEMIC_METADATA_SOURCE_MISSING",
        "STACKEMIC_METADATA_TIMEOUT",
        "STACKEMIC_METADATA_WORKER_UNAVAILABLE",
    }
    return "unavailable" if code in unavailable_codes else "invalid"


__all__ = [
    "MetadataResolver",
    "MetadataResolverProtocol",
    "MetadataResolveResult",
]
