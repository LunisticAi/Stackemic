from pathlib import Path
from types import SimpleNamespace

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic_lsp.features.symbols import register_symbol_handlers
from stackemic_lsp.workspace import WorkspaceState


def test_document_and_workspace_symbols_use_utf16_ranges(tmp_path: Path) -> None:
    uri = (tmp_path / "symbols.py").as_uri()
    source = "# 🦄\nfrom stackemic import BaseModel\nclass User(BaseModel):\n    name: str\n"
    workspace = WorkspaceState(tmp_path, ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path)))
    workspace.open_document(uri, source)
    handlers: dict[str, object] = {}

    class Server:
        def feature(self, name: str):
            def register(handler: object) -> object:
                handlers[name] = handler
                return handler

            return register

    register_symbol_handlers(Server(), workspace)
    document = handlers["textDocument/documentSymbol"](
        SimpleNamespace(text_document=SimpleNamespace(uri=uri))
    )
    workspace_symbols = handlers["workspace/symbol"](SimpleNamespace(query="User"))

    assert any(symbol["name"] == "User" for symbol in document)
    assert any(symbol["name"] == "User" for symbol in workspace_symbols)


def test_endpoint_symbol_shows_the_route_and_not_the_internal_id() -> None:
    from types import SimpleNamespace

    from stackemic_lsp.features.symbols import _endpoint_display_name

    served = SimpleNamespace(
        metadata_id="stack_1:stack_1:app.Item:post:POST:/api/items",
        metadata=SimpleNamespace(http_method="POST", path="/api/items"),
        model_name="Item",
        method_name="post",
    )
    source_only = SimpleNamespace(
        metadata_id=None, metadata=None, model_name="Item", method_name="post"
    )

    assert _endpoint_display_name(served) == "POST /api/items"
    assert _endpoint_display_name(source_only) == "Item.post"
