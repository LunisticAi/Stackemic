from pathlib import Path

from stackemic.tooling.analysis import (
    AnalyzerConfig,
    InlayHint,
    MethodContract,
    MethodParameterContract,
    ProjectAnalyzer,
    RepositoryAnalyzer,
)
from stackemic.tooling.analysis.types import SourceRange, StackemicDiagnostic


def test_analysis_package_contract() -> None:
    assert AnalyzerConfig(project_root=Path("."))
    SourceRange(path=Path("model.py"), start_line=1, start_col=1, end_line=1, end_col=2)
    StackemicDiagnostic(
        code="X",
        message="",
        severity="error",
        range=SourceRange(path=Path("m.py"), start_line=1, start_col=0, end_line=1, end_col=0),
    )
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("m.py"), "class A(Model):\n    pass\n")
    assert result.source.path == Path("m.py")
    repository_analyzer = RepositoryAnalyzer(AnalyzerConfig(project_root=Path(".")))
    assert repository_analyzer.application_for(Path("m.py")).root
    MethodContract(
        model_name="A",
        method_name="run",
        route_id=None,
        source=None,
        metadata=None,
        parameters=(),
        return_annotation=None,
    )
    MethodParameterContract(
        name="self",
        role="self",
        source_annotation=None,
        resolved_type="EndpointContext",
        type_source="endpoint_context",
        range=SourceRange(path=Path("m.py"), start_line=1, start_col=0, end_line=1, end_col=4),
        annotation_range=None,
        requires_source_annotation=False,
    )
    InlayHint(line=1, character=0, label="hint")
