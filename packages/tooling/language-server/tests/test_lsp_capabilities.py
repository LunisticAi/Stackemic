from __future__ import annotations

import sys
import types

import pytest
from lsprotocol.types import TextDocumentSyncKind
from stackemic_lsp import server


def test_server_advertises_only_implemented_capabilities() -> None:
    handlers: dict[str, object] = {}
    instances: list[object] = []

    class FakeLanguageServer:
        def __init__(self, name: str, version: str, **kwargs: object) -> None:
            self.text_document_sync_kind = kwargs["text_document_sync_kind"]
            instances.append(self)

        def feature(self, *args: object, **kwargs: object):
            def decorator(func: object) -> object:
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
    fake_pygls.lsp = fake_pygls_lsp
    fake_pygls_lsp.server = fake_pygls_server

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "pygls", fake_pygls)
        patch.setitem(sys.modules, "pygls.lsp", fake_pygls_lsp)
        patch.setitem(sys.modules, "pygls.lsp.server", fake_pygls_server)
        patch.setattr(sys, "argv", ["stackemic-lsp", "--stdio"])
        server.main()

    assert instances[0].text_document_sync_kind == TextDocumentSyncKind.Full
    assert "textDocument/documentSymbol" in handlers
    assert "workspace/symbol" in handlers
    assert "textDocument/inlayHint" in handlers
    assert "textDocument/definition" not in handlers
    assert "textDocument/references" not in handlers
    assert "textDocument/signatureHelp" not in handlers
