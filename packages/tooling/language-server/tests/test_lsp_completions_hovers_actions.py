from pathlib import Path
from types import SimpleNamespace

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.code_actions import code_actions_for_diagnostic
from stackemic.tooling.analysis.completions import completion_items_for_position
from stackemic.tooling.analysis.hovers import hover_for_position
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
    MetadataStack,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_method_contract import check_method_contracts
from stackemic.tooling.analysis.source_index import index_source
from stackemic_lsp.features.code_actions import register_code_action_handlers
from stackemic_lsp.protocol import _diagnostic_payload_to_protocol, diagnostic_to_lsp


def _metadata_snapshot() -> MetadataSnapshot:
    return MetadataSnapshot(
        config={},
        models={
            "User": MetadataModel(
                name="User",
                module="__main__",
                tablename="users",
                route_base="users",
                fields=(
                    MetadataField(name="user_id", type="int"),
                    MetadataField(name="name", type="str"),
                ),
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="get",
                options={"policies": {"audit": True}, "validation": "required", "health": "active"},
            ),
        ),
        stacks={
            "User": MetadataStack(name="User", primary="User", models=("User",)),
        },
        source=MetadataSource(),
        artifacts=MetadataArtifacts(
            client={
                "operations": {
                    "User:GET:/users": {"id": "listUsers"},
                }
            }
        ),
    )


def test_cursor_aware_field_and_session_completions() -> None:
    source = """from stackemic import BaseModel, Stack, GET, Session

class User(Stack(BaseModel)):
    name: str

    @GET()
    def list(self, user_id: str):
        return Session.query(User).all()
"""
    result = reconcile_source_metadata(
        index_source(Path("/tmp/completion.py"), source), _metadata_snapshot()
    )
    completion = completion_items_for_position(result, 7, 8)
    labels = [item.label for item in completion]
    assert "name" in labels
    assert "Session" in labels


def test_field_and_session_completions_inside_a_private_method() -> None:
    source = """from stackemic import BaseModel, Stack, Session

class User(Stack(BaseModel)):
    name: str

    def helper(self):
        return Session.query(User).all()
"""
    result = reconcile_source_metadata(
        index_source(Path("/tmp/private_completion.py"), source), _metadata_snapshot()
    )
    completion = completion_items_for_position(result, 6, 8)
    labels = [item.label for item in completion]
    assert "name" in labels
    assert "Session" in labels


def test_decorator_option_completion_inside_decorator_call() -> None:
    source = """from stackemic import BaseModel, Stack, GET

class User(Stack(BaseModel)):
    @GET("/users")
    def list(self, user_id: str):
        pass
"""
    result = reconcile_source_metadata(
        index_source(Path("/tmp/decorator_option.py"), source), _metadata_snapshot()
    )
    completion = completion_items_for_position(result, 3, 5)
    labels = [item.label for item in completion]
    assert "cache_ttl" in labels


def test_plugin_option_completion_from_plugin_constructor() -> None:
    source = """from stackemic import BaseModel, Stack

class AuditPlugin:
    name = "audit"
    include_archived: bool


class User(Stack(BaseModel, plugins=[AuditPlugin(include_archived=True)])):
    pass
"""
    result = reconcile_source_metadata(
        index_source(Path("/tmp/plugin_completion.py"), source), _metadata_snapshot()
    )
    completion = completion_items_for_position(result, 7, 38)
    labels = [item.label for item in completion]
    assert "include_archived" in labels


def test_plugin_option_hover_from_plugin_constructor() -> None:
    source = """from stackemic import BaseModel, Stack

class AuditPlugin:
    name = "audit"
    include_archived: bool


class User(Stack(BaseModel, plugins=[AuditPlugin(include_archived=True)])):
    pass
"""
    facts = reconcile_source_metadata(
        index_source(Path("/tmp/plugin_hover.py"), source), _metadata_snapshot()
    )
    hover = hover_for_position(facts, 7, 50)
    assert hover is not None
    assert "Plugin option `include_archived`" in hover["contents"]["value"]


def test_hovers_for_stackemic_features() -> None:
    source = """from stackemic import BaseModel, Stack, GET, Session

class User(Stack(BaseModel)):
    __tablename__ = "users"
    user_id: int

    @GET("/users")
    def get(self, user_id: int):
        return Session.query(User).all()
"""
    facts = reconcile_source_metadata(
        index_source(Path("/tmp/hover.py"), source), _metadata_snapshot()
    )

    field_hover = hover_for_position(facts, 4, 5)
    assert field_hover is not None
    assert "user_id" in field_hover["contents"]["value"]

    magic_hover = hover_for_position(facts, 3, 5)
    assert magic_hover is not None
    assert "__tablename__" in magic_hover["contents"]["value"]

    decorator_hover = hover_for_position(facts, 6, 5)
    assert decorator_hover is not None
    assert "Stackemic decorator" in decorator_hover["contents"]["value"]

    assert hover_for_position(facts, 2, 0) is None
    stack_hover = hover_for_position(facts, 2, 7)
    assert stack_hover is not None
    assert stack_hover["contents"]["value"].startswith("### Stack `User`")


def test_code_action_for_self_mismatch() -> None:
    source = """\
from stackemic import BaseModel, GET

class User(BaseModel):
    @GET()
    def list(name):
        pass
"""
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/action.py"), source)
    contract_document = reconcile_source_metadata(
        index_source(Path("/tmp/action.py"), source), _metadata_snapshot()
    )
    diag = next(
        d
        for d in check_method_contracts(contract_document)
        if d.code == "STACKEMIC_ENDPOINT_SELF_REQUIRED"
    )
    actions = code_actions_for_diagnostic(result.source, source, diag)
    assert actions and actions[0].title == "Add `self`"
    assert actions[0].edit.start_line == 5


def test_missing_endpoint_return_annotation_is_information_only() -> None:
    source = "from stackemic import BaseModel, GET\nclass User(BaseModel):\n @GET()\n def list(self):\n  pass\n"
    document = reconcile_source_metadata(
        index_source(Path("/tmp/return_type.py"), source), _metadata_snapshot()
    )

    diagnostic = next(
        item
        for item in check_method_contracts(document)
        if item.code == "STACKEMIC_ENDPOINT_RETURN_TYPE_RECOMMENDED"
    )

    assert diagnostic.severity == "info"


def test_code_action_handler_honors_context_and_preserves_diagnostic() -> None:
    source = "from stackemic import BaseModel, GET\nclass User(BaseModel):\n @GET()\n def list(name):\n  pass\n"
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path("/tmp")))
    result = analyzer.analyze_source(Path("/tmp/action.py"), source)
    diagnostic = next(
        item for item in result.diagnostics if item.code == "STACKEMIC_ENDPOINT_SELF_REQUIRED"
    )
    protocol_diagnostic = _diagnostic_payload_to_protocol(diagnostic_to_lsp(diagnostic, source))
    uri = "file:///tmp/action.py"
    workspace = SimpleNamespace(
        analyses={uri: result},
        documents={uri: source},
    )
    handlers: dict[str, object] = {}

    class Server:
        def feature(self, name: str):
            def register(handler: object) -> object:
                handlers[name] = handler
                return handler

            return register

    register_code_action_handlers(Server(), workspace)
    params = SimpleNamespace(
        text_document=SimpleNamespace(uri=uri),
        range=protocol_diagnostic.range,
        context=SimpleNamespace(diagnostics=[protocol_diagnostic]),
    )

    actions = handlers["textDocument/codeAction"](params)

    assert len(actions) == 1
    assert actions[0]["diagnostics"][0] == diagnostic_to_lsp(diagnostic, source)
    params.context.diagnostics = []
    assert handlers["textDocument/codeAction"](params) == []


def test_stream_diagnostics_completion_and_hover_without_metadata():
    source = """from stackemic import BaseModel, STREAM, DELETE, Stream
class Events(BaseModel):
    @DELETE
    @STREAM
    def events(self):
        yield Stream.get('value')
"""
    result = ProjectAnalyzer(AnalyzerConfig(project_root=Path("."))).analyze_source(
        Path("/tmp/lsp_stream.py"),
        source,
    )
    diagnostics = [diagnostic_to_lsp(d) for d in result.diagnostics]
    assert any(d["code"] == "STACKEMIC_STREAM_HTTP_METHOD_INVALID" for d in diagnostics)
    assert any(d["code"] == "STACKEMIC_STREAM_CONTEXT_REQUIRED" for d in diagnostics)
    items = completion_items_for_position(result.document, 5, 15)
    assert next(i for i in items if i.label == "STREAM").insert_text == "@STREAM"
    hover = hover_for_position(result.document, 5, 15)
    assert "streaming response" in hover["contents"]["value"]
