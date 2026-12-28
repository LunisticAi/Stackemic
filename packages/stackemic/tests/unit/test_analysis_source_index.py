from pathlib import Path

from stackemic.tooling.analysis.source_index import index_source

SRC = """\
from stackemic import Model, GET, Stack
from stackemic.plugins.timestamp import Timestamps

class User(Model):
    __tablename__ = "users"
    __enums__ = {"status": ["draft", "published"]}
    name: str
    status: str

    @GET("/{id}")
    def get(self, id: int, user_id: int):
        return self

class Project(Model):
    __route__ = "projects"
    code: str

class AppStack(Stack(User, plugins=[Audit()])):
    pass
"""


def test_parse_document_collects_model_and_stack_facts() -> None:
    facts = index_source(Path("/tmp/sample.py"), SRC)
    assert any(m.name == "User" for m in facts.models)
    assert any(m.name == "Project" for m in facts.models)
    user = next(m for m in facts.models if m.name == "User")
    assert any(f.name == "name" for f in user.fields)
    assert any(dec.name == "GET" for method in user.methods for dec in method.decorators)
    assert any(call.name == "Stack" for call in facts.stack_calls)
    method = next(m for m in user.methods if m.name == "get")
    assert len(method.arg_ranges) == len(method.args)
    assert method.arg_ranges[0].start_line == method.range.start_line
    assert method.annotation_ranges[1] is not None


def test_parse_document_records_inline_stack_plugins() -> None:
    source = """\
from stackemic import Stack, Model

class User(Model):
    id: int

class App(Stack(User, plugins=[Audit(foo=1)])):
    pass
"""
    facts = index_source(Path("/tmp/plugins.py"), source)
    assert any(call[0] == "Audit" for call in facts.plugin_calls)


def test_parse_document_records_parameter_defaults() -> None:
    facts = index_source(
        Path("/tmp/parameter_defaults.py"),
        """\
from stackemic import BaseModel, GET

class User(BaseModel):
    status: str

    @GET("recent")
    def recent(self, status: str | None = None, limit: int = 20):
        return status
""",
    )

    method = facts.models[0].methods[0]

    assert method.arg_defaults == (
        ("self", None),
        ("status", "None"),
        ("limit", "20"),
    )


def test_parse_document_records_positional_only_parameter_defaults() -> None:
    facts = index_source(
        Path("/tmp/positional_only_defaults.py"),
        """\
from stackemic import BaseModel, GET

class User(BaseModel):
    @GET("recent")
    def recent(self, limit: int = 20, /):
        return limit
""",
    )

    method = facts.models[0].methods[0]

    assert method.args == ("self", "limit")
    assert method.arg_defaults == (("self", None), ("limit", "20"))
