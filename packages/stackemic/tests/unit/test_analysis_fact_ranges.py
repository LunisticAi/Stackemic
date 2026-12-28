from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.source_types import SourceBodyReference


def _analyze(source: str):
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    return analyzer.analyze_source(Path("/tmp/stackemic_fact_ranges.py"), source)


def test_field_and_annotation_ranges_are_recorded() -> None:
    result = _analyze(
        """
from stackemic import BaseModel, Stack, GET, Session

class User(Stack(BaseModel)):
    name: str

    @GET()
    def list(self, user_id: str):
        return Session.query(user_id)
"""
    )
    model = result.source.models[0]
    field = model.fields[0]

    assert field.range.start_line == 5
    assert field.range.start_col == 4
    assert field.range.end_line == 5
    assert field.annotation_range is not None
    assert field.annotation_range.start_line == 5
    assert field.annotation_range.start_col == 10


def test_magic_name_and_value_ranges_are_recorded() -> None:
    result = _analyze(
        """
from stackemic import BaseModel, Stack

class User(Stack(BaseModel)):
    __tablename__ = "users"
"""
    )
    model = result.source.models[0]
    magic = model.magic[0]

    assert magic.name == "__tablename__"
    assert magic.value == "users"
    assert magic.range.start_line == 5
    assert magic.range.start_col == 4
    assert magic.range.end_col >= 16
    assert magic.value_range.start_line == 5
    assert magic.value_range.start_col >= 18


def test_decorator_name_and_option_ranges_are_recorded() -> None:
    result = _analyze(
        """
from stackemic import BaseModel, Stack, GET

class User(Stack(BaseModel)):

    @GET("/users", summary="All users")
    def list(self):
        return None
"""
    )
    method = result.source.models[0].methods[0]
    decorator = method.decorators[0]

    assert decorator.name_range is not None
    assert decorator.name_range.start_line == 6
    assert decorator.name_range.start_col == 5
    assert decorator.route_range is not None
    assert (decorator.route_range.start_col, decorator.route_range.end_col) == (9, 17)
    assert decorator.option_ranges[0].name == "summary"
    option_range = decorator.option_ranges[0].range
    assert option_range.start_line == 6
    assert option_range.start_col == 19
    assert decorator.option_ranges[0].source_text == '"All users"'


def test_method_body_references_are_recorded() -> None:
    result = _analyze(
        """
from stackemic import BaseModel, Stack, GET, Session

class User(Stack(BaseModel)):

    @GET()
    def list(self):
        return Session.query()
"""
    )
    method = result.source.models[0].methods[0]
    assert any(
        ref.kind == "attribute_call" and ref.name == "Session.query"
        for ref in method.body_references
    )
    assert any(ref.kind == "name" and ref.name == "Session" for ref in method.body_references)
    ref = next(ref for ref in method.body_references if ref.name == "Session")
    assert isinstance(ref, SourceBodyReference)
    assert ref.range.start_line == 8
