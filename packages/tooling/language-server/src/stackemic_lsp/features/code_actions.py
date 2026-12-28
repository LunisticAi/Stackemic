from __future__ import annotations

from typing import TYPE_CHECKING

from stackemic.tooling.analysis.code_actions import code_actions_for_diagnostic

from ..protocol import _text_document, code_action_to_lsp, diagnostic_to_lsp
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import CodeActionParams
    from pygls.lsp.server import LanguageServer


def register_code_action_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature("textDocument/codeAction")
    def code_action(params: CodeActionParams) -> list[dict[str, object]]:
        uri = _text_document(params).uri
        result = workspace.analyses.get(uri)
        if not result:
            return []
        text = workspace.documents.get(uri, "")
        context = params.context
        requested = {
            (
                str(item.code),
                item.message,
                item.range.start.line,
                item.range.start.character,
                item.range.end.line,
                item.range.end.character,
            )
            for item in context.diagnostics
        }
        request_start = (params.range.start.line, params.range.start.character)
        request_end = (params.range.end.line, params.range.end.character)
        actions: list[dict[str, object]] = []
        for diag in result.diagnostics:
            payload = diagnostic_to_lsp(diag, text)
            diag_range = payload["range"]
            diag_key = (
                str(payload["code"]),
                payload["message"],
                diag_range["start"]["line"],
                diag_range["start"]["character"],
                diag_range["end"]["line"],
                diag_range["end"]["character"],
            )
            if diag_key not in requested:
                continue
            diag_start = (diag_range["start"]["line"], diag_range["start"]["character"])
            diag_end = (diag_range["end"]["line"], diag_range["end"]["character"])
            if diag_end < request_start or request_end < diag_start:
                continue
            actions.extend(
                code_action_to_lsp(action, uri, text, diag)
                for action in code_actions_for_diagnostic(result.source, text, diag)
            )
        return actions
