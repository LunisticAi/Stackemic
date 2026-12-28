"""Repository-aware analyzer that partitions files by owning application."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Mapping, Protocol

from stackemic.tooling.trust import is_trusted

from .applications import ApplicationContext, ApplicationLocator
from .config import AnalyzerConfig
from .metadata_resolver import (
    MetadataResolver,
    MetadataResolveResult,
    MetadataResolverProtocol,
)
from .metadata_types import MetadataDiagnostic
from .project import GraphState, ProjectAnalyzer
from .reconciled_types import ProjectAnalysis, ProjectBatchAnalysis
from .types import StackemicDiagnostic


class AnalyzerFactory(Protocol):
    def __call__(
        self,
        config: AnalyzerConfig,
        resolver: MetadataResolverProtocol,
    ) -> ProjectAnalyzer: ...


ResolverFactory = Callable[[AnalyzerConfig], MetadataResolverProtocol]


class RepositoryAnalyzer:
    def __init__(
        self,
        config: AnalyzerConfig,
        *,
        locator: ApplicationLocator | None = None,
        resolver_factory: ResolverFactory | None = None,
        analyzer_factory: AnalyzerFactory | None = None,
    ) -> None:
        self.config = config
        self.locator = locator or ApplicationLocator(config)
        self._resolver_factory = resolver_factory or MetadataResolver
        self._analyzer_factory = analyzer_factory or _project_analyzer
        self._analyzers: dict[str, ProjectAnalyzer] = {}

    def application_for(self, path: Path | str) -> ApplicationContext:
        return self.locator.locate(path)

    def analyze_source(self, path: Path | str, source: str) -> ProjectAnalysis:
        path_obj = Path(path).expanduser().resolve()
        batch = self.analyze_files((path_obj,), source_overlays={path_obj: source})
        return _analysis_with_project_diagnostics(batch, path_obj)

    def analyze_file(self, path: Path | str) -> ProjectAnalysis:
        path_obj = Path(path).expanduser().resolve()
        batch = self.analyze_files((path_obj,))
        return _analysis_with_project_diagnostics(batch, path_obj)

    def analyze_files(
        self,
        paths: Iterable[Path | str],
        *,
        source_overlays: Mapping[Path, str] | None = None,
    ) -> ProjectBatchAnalysis:
        normalized_paths = tuple(dict.fromkeys(Path(path).expanduser().resolve() for path in paths))
        if not normalized_paths:
            return ProjectBatchAnalysis(analyses=())

        overlays = {
            Path(path).expanduser().resolve(): source
            for path, source in (source_overlays or {}).items()
        }
        analyses_by_path: dict[Path, ProjectAnalysis] = {}
        project_diagnostics: list[StackemicDiagnostic] = []
        for partition in self.locator.partition(normalized_paths):
            analyzer = self._analyzer_for(partition.application)
            partition_overlays = {
                path: overlays[path] for path in partition.paths if path in overlays
            }
            batch = analyzer.analyze_files(
                partition.paths,
                source_overlays=partition_overlays,
            )
            for analysis in batch.analyses:
                analyses_by_path[analysis.source.path.resolve()] = analysis
            project_diagnostics.extend(batch.project_diagnostics)

        return ProjectBatchAnalysis(
            analyses=tuple(analyses_by_path[path] for path in normalized_paths),
            project_diagnostics=tuple(project_diagnostics),
        )

    def graph_state(self, path: Path | str) -> GraphState:
        """The app graph state of the application that owns `path`."""
        application = self.application_for(Path(path).expanduser().resolve())
        return self._analyzer_for(application).graph_state()

    def clear(self) -> None:
        for analyzer in self._analyzers.values():
            analyzer.invalidate_metadata()
        self._analyzers.clear()

    def _analyzer_for(self, application: ApplicationContext) -> ProjectAnalyzer:
        analyzer = self._analyzers.get(application.identity)
        if analyzer is not None:
            return analyzer
        resolver: MetadataResolverProtocol
        if application.diagnostics:
            resolver = _ResolvedFailure(
                MetadataResolveResult(
                    status="invalid",
                    diagnostics=application.diagnostics,
                    metadata=None,
                    provenance="application",
                )
            )
        elif application.config.trusted or is_trusted(application.config.project_root):
            resolver = self._resolver_factory(application.config)
        else:
            resolver = _ResolvedFailure(
                MetadataResolveResult(
                    status="unavailable",
                    diagnostics=(
                        MetadataDiagnostic(
                            code="STACKEMIC_METADATA_WORKSPACE_UNTRUSTED",
                            message=(
                                "Run 'stackemic trust add <path>' "
                                "to let Stackemic import this project."
                            ),
                            severity="warning",
                        ),
                    ),
                    metadata=None,
                    provenance="application",
                )
            )
        analyzer = self._analyzer_factory(application.config, resolver)
        self._analyzers[application.identity] = analyzer
        return analyzer


class _ResolvedFailure:
    def __init__(self, result: MetadataResolveResult) -> None:
        self.result = result

    def resolve(self) -> MetadataResolveResult:
        return self.result


def _project_analyzer(
    config: AnalyzerConfig,
    resolver: MetadataResolverProtocol,
) -> ProjectAnalyzer:
    return ProjectAnalyzer(config, resolver=resolver)


def _analysis_with_project_diagnostics(
    batch: ProjectBatchAnalysis,
    path: Path,
) -> ProjectAnalysis:
    analysis = batch.analysis_for(path)
    if not batch.project_diagnostics:
        return analysis
    return ProjectAnalysis(
        source=analysis.source,
        metadata=analysis.metadata,
        document=analysis.document,
        diagnostics=analysis.diagnostics + batch.project_diagnostics,
        metadata_snapshot=analysis.metadata_snapshot,
    )


__all__ = ["RepositoryAnalyzer"]
