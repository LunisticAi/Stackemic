from __future__ import annotations

from typing import TYPE_CHECKING

from stackemic.tooling.analysis.completions import completion_items_for_position

from ..protocol import _line_character, _position, _text_document, completion_to_lsp
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import CompletionParams
    from pygls.lsp.server import LanguageServer


def register_completion_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature("textDocument/completion")
    def completion(params: CompletionParams) -> dict[str, object]:
        uri = _text_document(params).uri
        result = workspace.analyses.get(uri) or workspace.analyses.get(uri.replace("file://", ""))
        if not result:
            return {"isIncomplete": False, "items": []}
        line, character = _line_character(_position(params))
        line, character = workspace.source_position(uri, line, character)
        completions = completion_items_for_position(result.document, line, character)
        return {"isIncomplete": False, "items": [completion_to_lsp(item) for item in completions]}
