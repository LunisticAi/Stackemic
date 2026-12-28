from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

from lsprotocol.types import Diagnostic, PublishDiagnosticsParams
from stackemic.tooling.analysis.reconciled_types import ProjectAnalysis

from ..protocol import (
    _content_changes,
    _diagnostic_payload_to_protocol,
    _extract_diag_payload,
    _text_document,
)
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import (
        DidChangeTextDocumentParams,
        DidCloseTextDocumentParams,
        DidOpenTextDocumentParams,
        DidSaveTextDocumentParams,
    )
    from pygls.lsp.server import LanguageServer


class _FullDocumentChange(Protocol):
    range: object | None
    text: str


def _publish_diagnostics(
    ls: LanguageServer,
    uri: str,
    result_or_diagnostics: ProjectAnalysis | object,
    source: str = "",
) -> None:
    diagnostics = _extract_diag_payload(uri, result_or_diagnostics, source)
    ls.text_document_publish_diagnostics(
        PublishDiagnosticsParams(
            uri=uri,
            diagnostics=[
                diagnostic
                if isinstance(diagnostic, Diagnostic)
                else _diagnostic_payload_to_protocol(diagnostic)
                for diagnostic in diagnostics
            ],
        )
    )


GRAPH_STATUS = "stackemic/graphStatus"


def _publish_graph_status(ls: LanguageServer, workspace: WorkspaceState, uri: str) -> None:
    ls.protocol.notify(GRAPH_STATUS, workspace.graph_status(uri))


def register_diagnostic_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature("textDocument/didOpen")
    def did_open(params: DidOpenTextDocumentParams) -> None:
        document = _text_document(params)
        uri = document.uri
        text = document.text
        result = workspace.open_document(uri, text, version=document.version)
        _publish_diagnostics(ls, uri, result, text)
        _publish_graph_status(ls, workspace, uri)

    @ls.feature("textDocument/didChange")
    def did_change(params: DidChangeTextDocumentParams) -> None:
        document = _text_document(params)
        uri = document.uri
        content_changes = _content_changes(params)
        if not content_changes:
            return
        # Server advertises full-document sync. Every change is a complete snapshot;
        # when a client batches snapshots, only the final snapshot is current.
        last_change = cast(_FullDocumentChange, content_changes[-1])
        if getattr(last_change, "range", None) is not None:
            return
        text = last_change.text
        result = workspace.change_document(uri, text, version=document.version)
        if result is not None:
            _publish_diagnostics(ls, uri, result, text)

    @ls.feature("textDocument/didSave")
    def did_save(params: DidSaveTextDocumentParams) -> None:
        # The graph comes from the saved files: reload it, then refresh every open file.
        uri = _text_document(params).uri
        for open_uri, result in workspace.refresh_metadata().items():
            _publish_diagnostics(ls, open_uri, result, workspace.documents.get(open_uri, ""))
        _publish_graph_status(ls, workspace, uri)

    @ls.feature("textDocument/didClose")
    def did_close(params: DidCloseTextDocumentParams) -> None:
        uri = _text_document(params).uri
        workspace.close_document(uri)
        _publish_diagnostics(ls, uri, [])
