from pathlib import Path
from types import SimpleNamespace

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciled_types import ProjectAnalysis
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source
from stackemic_lsp.features.commands import (
    _analysis_for_command,
    _find_method_at_position,
    register_command_handlers,
)
from stackemic_lsp.protocol import parse_command_request
from stackemic_lsp.server import _project_root_from_arg
from stackemic_lsp.workspace import WorkspaceState


def test_execute_command_payload_schema() -> None:
    request = parse_command_request(
        "stackemic.showRoutes",
        [
            {
                "uri": "file:///tmp/example.py",
                "text": "class A: ...",
                "path": "/tmp/example.py",
                "line": 12,
                "character": 4,
            }
        ],
    )
    assert request.command == "stackemic.showRoutes"
    assert request.uri == "file:///tmp/example.py"
    assert request.text == "class A: ..."
    assert request.path == "/tmp/example.py"
    assert request.line == 12
    assert request.character == 4


def test_runtime_analysis_is_cached_from_command_payload() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    workspace = WorkspaceState(Path("."), analyzer=analyzer)
    request = parse_command_request(
        "stackemic.showStackemicConfig",
        [
            {
                "uri": "file:///tmp/example.py",
                "text": "from stackemic import Model\n\nclass User(Model):\n    pass\n",
                "path": "/tmp/example.py",
            }
        ],
    )

    result = _analysis_for_command(workspace, request)
    assert result is not None
    assert workspace.analyses[request.uri] is result


def test_method_lookup_uses_cursor_position() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    workspace = WorkspaceState(Path("."), analyzer=analyzer)
    source = """from stackemic import Model, POST\n\nclass User(Model):\n    @POST('/create')\n    def create(self):\n        pass\n"""
    result = workspace.open_document("file:///tmp/example.py", source)
    model, method = _find_method_at_position(result, 4, 8)
    assert model is not None
    assert method is not None
    assert model.metadata_name == "User"
    assert method.name == "create"


def test_project_root_from_arg_default_to_cwd(tmp_path: Path) -> None:
    assert _project_root_from_arg(None) == Path.cwd().resolve()


def test_project_root_from_arg_explicit_path(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    assert _project_root_from_arg(str(root)) == root.resolve()


def _command_harness(tmp_path: Path):
    uri = (tmp_path / "commands.py").as_uri()
    source = "from stackemic import BaseModel, GET\nclass User(BaseModel):\n @GET()\n def find(self):\n  return None\n"
    snapshot = MetadataSnapshot(
        config={"name": "example"},
        models={
            "commands:User": MetadataModel(
                name="User", module="commands", tablename="users", route_base="users"
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="find",
                authored_route="find",
                owner_id="commands:User",
            ),
        ),
        stacks={},
        source=MetadataSource(module="app"),
        artifacts=MetadataArtifacts(),
        application_id="example-app",
        application_root=tmp_path,
    )
    source_index = index_source(tmp_path / "commands.py", source)
    document = reconcile_source_metadata(source_index, snapshot, source_module="commands")
    result = ProjectAnalysis(
        source=source_index,
        metadata=snapshot,
        document=document,
        diagnostics=(),
        metadata_snapshot=snapshot,
    )

    class Analyzer:
        def analyze_source(self, path: Path | str, text: str) -> ProjectAnalysis:
            return result

        def clear(self) -> None:
            pass

    workspace = WorkspaceState(tmp_path, Analyzer())
    workspace.open_document(uri, source)
    handlers: dict[str, object] = {}

    class Server:
        semantic_refreshes = 0
        inlay_refreshes = 0
        diagnostics: list[object] = []

        def command(self, name: str):
            def register(handler: object) -> object:
                handlers[name] = handler
                return handler

            return register

        def text_document_publish_diagnostics(self, payload: object) -> None:
            self.diagnostics.append(payload)

        def workspace_semantic_tokens_refresh(self, params: None) -> None:
            self.semantic_refreshes += 1

        def workspace_inlay_hint_refresh(self, params: None) -> None:
            self.inlay_refreshes += 1

    server = Server()
    register_command_handlers(server, workspace)

    def execute(params: SimpleNamespace):
        return handlers[params.command](*(params.arguments or []))

    return execute, server, workspace, uri, source


def test_metadata_snapshot_command_is_full_and_distinct_from_config(tmp_path: Path) -> None:
    execute, _server, _workspace, uri, source = _command_harness(tmp_path)
    payload = {"uri": uri, "path": str(tmp_path / "commands.py"), "text": source}

    snapshot = execute(
        SimpleNamespace(command="stackemic.showMetadataSnapshot", arguments=[payload])
    )
    config = execute(SimpleNamespace(command="stackemic.showStackemicConfig", arguments=[payload]))

    assert snapshot["kind"] == "json"
    assert snapshot["title"] == "Stackemic metadata snapshot"
    assert snapshot["value"]["config"] == {"name": "example"}
    assert snapshot["value"]["application_id"] == "example-app"
    assert snapshot["value"]["application_root"] == str(tmp_path)
    assert config == {
        "kind": "json",
        "title": "Stackemic configuration",
        "value": {"name": "example"},
    }


def test_routes_command_returns_structured_navigable_routes(tmp_path: Path) -> None:
    execute, _server, _workspace, uri, source = _command_harness(tmp_path)
    payload = {"uri": uri, "path": str(tmp_path / "commands.py"), "text": source}

    result = execute(SimpleNamespace(command="stackemic.showRoutes", arguments=[payload]))

    assert result == {
        "kind": "routes",
        "title": "Stackemic routes",
        "routes": [
            {
                "id": "User:GET:/users",
                "owner": "User",
                "methodName": "find",
                "path": "/users",
                "httpMethod": "GET",
                "policies": [],
                "health": "active",
                "source": {"uri": uri, "line": 3, "character": 1},
            }
        ],
    }


def test_explain_endpoint_uses_payload_cursor(tmp_path: Path) -> None:
    execute, _server, _workspace, uri, source = _command_harness(tmp_path)
    payload = {
        "uri": uri,
        "path": str(tmp_path / "commands.py"),
        "text": source,
        "line": 3,
        "character": 5,
    }

    result = execute(SimpleNamespace(command="stackemic.explainEndpoint", arguments=[payload]))

    assert result["kind"] == "markdown"
    assert result["title"] == "User.find"
    assert "GET" in result["markdown"]


def test_refresh_metadata_republishes_and_requests_feature_refresh(tmp_path: Path) -> None:
    execute, server, _workspace, uri, source = _command_harness(tmp_path)
    payload = {"uri": uri, "path": str(tmp_path / "commands.py"), "text": source}

    assert execute(SimpleNamespace(command="stackemic.refreshMetadata", arguments=[payload])) == {
        "kind": "refresh",
        "message": "Metadata refreshed.",
        "documentCount": 1,
    }
    assert len(server.diagnostics) == 1
    assert server.semantic_refreshes == 1
    assert server.inlay_refreshes == 1


def test_command_failures_use_one_structured_error_contract(tmp_path: Path) -> None:
    execute, _server, workspace, uri, source = _command_harness(tmp_path)
    payload = {"uri": uri, "path": str(tmp_path / "commands.py"), "text": source}
    workspace.analyses.clear()
    workspace.documents.clear()

    no_document = execute(
        SimpleNamespace(
            command="stackemic.showRoutes",
            arguments=[{"uri": uri, "path": payload["path"], "text": ""}],
        )
    )
    no_cursor = execute(SimpleNamespace(command="stackemic.explainEndpoint", arguments=[payload]))

    assert no_document == {
        "kind": "error",
        "code": "STACKEMIC_DOCUMENT_NOT_ANALYZED",
        "message": "Open a Python file in this workspace first.",
    }
    assert no_cursor == {
        "kind": "error",
        "code": "STACKEMIC_ENDPOINT_NOT_SELECTED",
        "message": "Place the cursor inside an endpoint method.",
    }
