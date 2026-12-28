from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.types import SourceExpression


def _analyze(source: str):
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    return analyzer.analyze_source(Path("/tmp/stackemic_stack_facts.py"), source)


def test_stack_call_uses_name_expression_for_class_reference() -> None:
    result = _analyze(
        """from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n    pass\n"""
    )
    stack_call = result.source.stack_calls[0]
    assert stack_call.raw_arguments[0] == SourceExpression(
        kind="name",
        text="BaseModel",
        value="BaseModel",
        range=stack_call.raw_arguments[0].range,
    )


def test_stack_call_uses_string_expression_for_quoted_primary() -> None:
    result = _analyze(
        """from stackemic import BaseModel, Stack\n\nclass User(Stack(\"BaseModel\")):\n    pass\n"""
    )
    stack_call = result.source.stack_calls[0]
    assert stack_call.raw_arguments[0] == SourceExpression(
        kind="string",
        text="'BaseModel'",
        value="BaseModel",
        range=stack_call.raw_arguments[0].range,
    )
