"""Static Stackemic analyzer used by editor tooling."""

from .config import AnalyzerConfig
from .inlay_hints import InlayHint
from .method_contracts import MethodContract, MethodParameterContract
from .project import ProjectAnalyzer
from .reconciled_types import ProjectAnalysis, ProjectBatchAnalysis
from .repository import RepositoryAnalyzer
from .source_types import SourceIndex
from .types import AnalysisResult, SourceRange, StackemicDiagnostic

__all__ = [
    "AnalyzerConfig",
    "SourceRange",
    "StackemicDiagnostic",
    "AnalysisResult",
    "SourceIndex",
    "ProjectAnalyzer",
    "RepositoryAnalyzer",
    "ProjectBatchAnalysis",
    "ProjectAnalysis",
    "MethodContract",
    "MethodParameterContract",
    "InlayHint",
]
