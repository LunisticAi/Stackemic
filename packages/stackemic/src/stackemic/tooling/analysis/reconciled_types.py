"""Reconciled DTOs used by metadata-backed analyzer features."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Literal

from .metadata_types import (
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataStack,
)
from .source_types import (
    SourceField,
    SourceIndex,
    SourceMethod,
    SourceModel,
    SourcePlugin,
    SourcePluginOption,
    SourceRange,
    SourceStackCall,
)
from .types import StackemicDiagnostic

if TYPE_CHECKING:
    from .method_contracts import MethodContract


@dataclass(frozen=True)
class ReconcileDiagnostic:
    code: str
    message: str
    severity: Literal["error", "warning", "info"] = "error"
    range: SourceRange | None = None


@dataclass(frozen=True)
class ReconciledField:
    metadata_key: str | None
    source: SourceField | None
    metadata: MetadataField | None


@dataclass(frozen=True)
class ReconciledEndpoint:
    metadata_id: str | None
    method_name: str
    source: SourceMethod | None
    metadata: MetadataRoute | None
    model_name: str | None


@dataclass(frozen=True)
class ReconciledModel:
    metadata_name: str
    source: SourceModel | None
    metadata: MetadataModel | None
    fields: tuple[ReconciledField, ...] = ()
    module: str | None = None


@dataclass(frozen=True)
class ReconciledStack:
    metadata_name: str
    source: SourceStackCall | None
    metadata: MetadataStack | None


@dataclass(frozen=True)
class ReconciledPlugin:
    metadata_name: str | None
    source: SourcePlugin | None
    metadata: object | None = None


@dataclass(frozen=True)
class ReconciledDocument:
    source: SourceIndex
    metadata: MetadataSnapshot | None
    models: tuple[ReconciledModel, ...]
    endpoints: tuple[ReconciledEndpoint, ...]
    stacks: tuple[ReconciledStack, ...]
    plugins: tuple[ReconciledPlugin, ...]
    method_contracts: tuple["MethodContract", ...] = ()
    plugin_options: tuple[SourcePluginOption, ...] = ()
    unmatched_metadata_models: tuple[str, ...] = ()
    unmatched_metadata_routes: tuple[str, ...] = ()
    unmatched_metadata_stacks: tuple[str, ...] = ()
    diagnostics: tuple[ReconcileDiagnostic, ...] = ()


@dataclass(frozen=True)
class ProjectAnalysis:
    source: SourceIndex
    metadata: MetadataSnapshot | None
    document: ReconciledDocument
    diagnostics: tuple[StackemicDiagnostic, ...]
    metadata_snapshot: MetadataSnapshot | None = None


@dataclass(frozen=True)
class ProjectBatchAnalysis:
    analyses: tuple[ProjectAnalysis, ...]
    project_diagnostics: tuple[StackemicDiagnostic, ...] = ()

    def analysis_for(self, path: Path) -> ProjectAnalysis:
        normalized = path.resolve()
        for analysis in self.analyses:
            if analysis.source.path.resolve() == normalized:
                return analysis
        raise KeyError(path)

    @property
    def diagnostics(self) -> tuple[StackemicDiagnostic, ...]:
        return _unique_diagnostics(
            (diagnostic for analysis in self.analyses for diagnostic in analysis.diagnostics),
            self.project_diagnostics,
        )


def _unique_diagnostics(
    diagnostics: Iterable[StackemicDiagnostic],
    additional: Iterable[StackemicDiagnostic] = (),
) -> tuple[StackemicDiagnostic, ...]:
    unique: list[StackemicDiagnostic] = []
    seen: set[tuple[object, ...]] = set()
    for diagnostic in (*diagnostics, *additional):
        key = (
            diagnostic.code,
            diagnostic.message,
            diagnostic.severity,
            diagnostic.range.path,
            diagnostic.range.start_line,
            diagnostic.range.start_col,
            diagnostic.range.end_line,
            diagnostic.range.end_col,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(diagnostic)
    return tuple(unique)


__all__ = [
    "ProjectBatchAnalysis",
    "ProjectAnalysis",
    "ReconciledDocument",
    "ReconciledEndpoint",
    "ReconciledField",
    "ReconciledModel",
    "ReconciledPlugin",
    "ReconciledStack",
    "ReconcileDiagnostic",
]
