from pathlib import Path
from types import SimpleNamespace

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic_lsp.features.inlay_hints import register_inlay_hint_handlers
from stackemic_lsp.workspace import WorkspaceState


def test_inlay_hints_are_available_without_signature_help(tmp_path: Path) -> None:
    uri = (tmp_path / "hints.py").as_uri()
    source = "from stackemic import BaseModel, GET\nclass User(BaseModel):\n @GET()\n def find(self):\n  return None\n"
    workspace = WorkspaceState(tmp_path, ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path)))
    workspace.open_document(uri, source)
    handlers: dict[str, object] = {}

    class Server:
        def feature(self, name: str):
            def register(handler: object) -> object:
                handlers[name] = handler
                return handler

            return register

    register_inlay_hint_handlers(Server(), workspace)
    result = handlers["textDocument/inlayHint"](
        SimpleNamespace(text_document=SimpleNamespace(uri=uri))
    )
    assert isinstance(result, list)


def test_inlay_hints_use_lsp_kinds_and_hide_unresolved_routes(tmp_path: Path) -> None:
    uri = (tmp_path / "hints.py").as_uri()
    source = "from stackemic import BaseModel, GET\nclass User(BaseModel):\n @GET()\n def find(self):\n  return None\n"
    workspace = WorkspaceState(tmp_path, ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path)))
    workspace.open_document(uri, source)
    handlers: dict[str, object] = {}

    class Server:
        def feature(self, name: str):
            def register(handler: object) -> object:
                handlers[name] = handler
                return handler

            return register

    register_inlay_hint_handlers(Server(), workspace)
    result = handlers["textDocument/inlayHint"](
        SimpleNamespace(text_document=SimpleNamespace(uri=uri))
    )
    assert result == [
        {
            "position": {"line": 1, "character": 22},
            "label": "1 endpoint",
            "paddingLeft": True,
            "paddingRight": False,
        },
        {
            "position": {"line": 3, "character": 14},
            "label": ": EndpointContext",
            "kind": 1,
            "paddingLeft": False,
            "paddingRight": False,
        },
    ]
