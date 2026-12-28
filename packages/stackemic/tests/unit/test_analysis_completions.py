from pathlib import Path

from stackemic.core.models.decorators import HTTP_DECORATOR_OPTION_NAMES
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.completions import collect_completions

SOURCE = """\
from stackemic import Model, GET, Session
class User(Model):
    __tablename__ = "users"
    name: str

    @GET("/users")
    def list(self, user_id: int):
        return Session.query(User).all()
"""


def test_completion_contains_decorator_options_and_magic() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), SOURCE
    )
    items = collect_completions(result.document, line=7, character=20)
    labels = {item.label for item in items}
    assert "Session" in labels

    field_items = collect_completions(result.document, line=7, character=20)
    assert any(i.kind == "field_parameter" and i.label == "name" for i in field_items)
    assert "__route__" in {item.label for item in field_items}
    assert "__constraints__" in {item.label for item in field_items}


def test_completion_decorator_option_surface_is_canonical() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), SOURCE
    )
    items = collect_completions(result.document, line=5, character=6)
    labels = {item.label for item in items}
    assert set(HTTP_DECORATOR_OPTION_NAMES).issubset(labels)
    assert "documentation" not in labels


def test_stream_completion_replaces_http_execution_flags() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), SOURCE
    )
    labels = {item.label for item in collect_completions(result.document, line=5, character=6)}
    assert "STREAM" in labels
    assert "stream" not in labels
    assert "is_async" not in labels


ENDPOINT_DICTIONARY_SOURCE = """\
api.typer.application(
    common={"Task.list": {"summary": "s"}},
    extend={"Task.list": {"command": "x"}},
)
"""


def test_endpoint_dictionary_completion_offers_common_keys_only_inside_common() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), ENDPOINT_DICTIONARY_SOURCE
    )
    common = {item.label for item in collect_completions(result.document, line=1, character=30)}
    assert "summary" in common and "tags" in common
    assert "command" not in common and "tool" not in common
    extend = {item.label for item in collect_completions(result.document, line=2, character=30)}
    assert {"command", "output", "summary"} <= extend
    assert "tool" not in extend


def test_completions_offer_the_method_kind_decorators() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), SOURCE
    )
    items = collect_completions(result.document, line=5, character=6)
    by_label = {item.label: item for item in items if item.kind == "decorator"}
    assert {"GET", "STREAM", "watch", "job", "network"} <= set(by_label)
    assert by_label["watch"].insert_text == '@watch("")'
    assert by_label["job"].insert_text == "@job()"
    assert by_label["network"].insert_text == "@network()"
    assert by_label["watch"].detail == "Stackemic method decorator"
    assert by_label["GET"].detail == "Stackemic endpoint decorator"


USER_DECORATOR_SOURCE = """\
from stackemic import BaseModel, GET, Session, Stack


def audited(fn):
    return fn


class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET("/x")
    @audited
    def read(self):
        return Session.query(User).all()
"""


def test_completions_inside_an_endpoint_with_a_user_decorator() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), USER_DECORATOR_SOURCE
    )
    items = collect_completions(result.document, line=14, character=20)
    labels = {item.label for item in items}
    assert "name" in labels
    assert "Session" in labels


WATCH_SOURCE = """\
from stackemic import BaseModel, watch
class Feed(BaseModel):
    @watch("a.json")
    def reload(self):
        pass
"""


def test_completions_offer_folder_inside_a_watch_decorator() -> None:
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/c.py"), WATCH_SOURCE
    )
    items = collect_completions(result.document, line=2, character=12)
    folder = [item for item in items if item.label == "Folder"]
    assert folder and folder[0].insert_text == 'Folder("")'
    outside = collect_completions(result.document, line=4, character=10)
    assert not [item for item in outside if item.label == "Folder"]
