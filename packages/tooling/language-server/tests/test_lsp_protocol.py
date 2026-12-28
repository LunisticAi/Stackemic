import inspect
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from lsprotocol.types import SemanticTokensLegend
from stackemic.tooling.analysis.config import AnalyzerConfig
from stackemic.tooling.analysis.project import ProjectAnalyzer
from stackemic_lsp import server
from stackemic_lsp.protocol import (
    SEMANTIC_TOKEN_MODIFIERS,
    SEMANTIC_TOKEN_TYPES,
    _content_changes,
    _diagnostic_payload_to_protocol,
    _line_character,
    _path_for_uri,
    _position,
    _text_document,
    code_action_to_lsp,
    endpoint_hover_result,
    parse_command_request,
)


def test_parse_command_request_requires_structured_payload() -> None:
    request = parse_command_request(
        "stackemic.showRoutes", [{"uri": "file:///x.py", "text": "print(1)", "path": "/tmp/x.py"}]
    )
    assert request.uri == "file:///x.py"
    assert request.text == "print(1)"
    assert request.path == "/tmp/x.py"


def test_file_uri_paths_preserve_windows_drives_and_unc_hosts() -> None:
    drive_path = (
        Path(r"C:\Users\Ada\example.py") if os.name == "nt" else Path("/C:/Users/Ada/example.py")
    )
    assert _path_for_uri("file:///C:/Users/Ada/example.py") == drive_path
    assert _path_for_uri("file://server/share/example.py") == Path("//server/share/example.py")
    assert _path_for_uri("file://localhost/tmp/a%20b.py") == Path("/tmp/a b.py")
    assert _path_for_uri("file://localhost/tmp/a%2520b.py") == Path("/tmp/a%20b.py")


def test_endpoint_hover_result_uses_matched_endpoint_metadata() -> None:
    source = """\
from stackemic import Model, POST

class User(Model):
    @POST("/create")
    def create(self):
        pass
"""
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/lsp.py"), source)
    hover = endpoint_hover_result("User", "create", result)
    text = hover["contents"]["value"]
    assert text.startswith("### `POST /create`")


def test_code_action_to_lsp_uses_document_uri() -> None:
    from stackemic.tooling.analysis.types import CodeAction, TextEdit

    action = CodeAction(
        title="Remove cls",
        kind="quickfix",
        diagnostic_code="STACKEMIC_ENDPOINT_CLS_FORBIDDEN",
        edit=TextEdit(start_line=1, start_col=0, end_line=1, end_col=3, replacement_text=""),
    )
    lsp = code_action_to_lsp(action, "file:///x.py")
    assert "file:///x.py" in lsp["edit"]["changes"]
    assert lsp["diagnostics"][0]["code"] == "STACKEMIC_ENDPOINT_CLS_FORBIDDEN"


def test_main_registers_semantic_tokens_legend_with_fake_pygls() -> None:
    features: list[tuple[tuple[object, ...], dict[str, object]]] = []
    handlers: dict[str, object] = {}

    class FakeLanguageServer:
        def __init__(self, name: str, version: str, **kwargs: object) -> None:
            self.name = name
            self.version = version

        def feature(self, *args: object, **kwargs: object):
            features.append((args, kwargs))

            def decorator(func: object) -> object:
                if args:
                    handlers[str(args[0])] = func
                return func

            return decorator

        def command(self, name: str):
            return self.feature(name)

        def start_io(self) -> None:
            return None

    fake_pygls = types.ModuleType("pygls")
    fake_pygls_lsp = types.ModuleType("pygls.lsp")
    fake_pygls_server = types.ModuleType("pygls.lsp.server")
    fake_pygls_server.LanguageServer = FakeLanguageServer
    fake_pygls_lsp.server = fake_pygls_server
    fake_pygls.lsp = fake_pygls_lsp

    with pytest.MonkeyPatch.context() as m:
        m.setitem(sys.modules, "pygls", fake_pygls)
        m.setitem(sys.modules, "pygls.lsp", fake_pygls_lsp)
        m.setitem(sys.modules, "pygls.lsp.server", fake_pygls_server)
        m.setattr(sys, "argv", ["fake", "--stdio"])
        server.main()

    tokens_features = [
        kwargs.get("options")
        for _args, kwargs in features
        if _args and _args[0] == "textDocument/semanticTokens/full"
    ]
    assert tokens_features, "semantic token feature was not registered"
    options = tokens_features[0]
    assert isinstance(options, SemanticTokensLegend)
    assert list(SEMANTIC_TOKEN_TYPES) == list(options.token_types)
    assert list(SEMANTIC_TOKEN_MODIFIERS) == list(options.token_modifiers)
    assert len(inspect.signature(handlers["textDocument/semanticTokens/full"]).parameters) == 1


def test_main_uses_installed_pygls_language_server_import() -> None:
    from pygls.lsp.server import LanguageServer

    assert LanguageServer.__name__ == "LanguageServer"


def test_lsp_protocol_helpers_accept_typed_pygls_params() -> None:
    params = SimpleNamespace(
        text_document=SimpleNamespace(uri="file:///typed.py", text="print(1)"),
        content_changes=[SimpleNamespace(text="print(2)")],
        position=SimpleNamespace(line=3, character=4),
    )

    assert _text_document(params).uri == "file:///typed.py"
    assert _content_changes(params)[0].text == "print(2)"
    assert _line_character(_position(params)) == (3, 4)


def test_publish_diagnostic_payload_is_converted_to_lsprotocol_diagnostic() -> None:
    diagnostic = _diagnostic_payload_to_protocol(
        {
            "code": "STACKEMIC_TEST",
            "message": "Example diagnostic",
            "severity": 2,
            "source": "stackemic",
            "range": {
                "start": {"line": 1, "character": 2},
                "end": {"line": 3, "character": 4},
            },
        }
    )

    assert diagnostic.code == "STACKEMIC_TEST"
    assert diagnostic.message == "Example diagnostic"
    assert diagnostic.range.start.line == 1
    assert diagnostic.range.end.character == 4
