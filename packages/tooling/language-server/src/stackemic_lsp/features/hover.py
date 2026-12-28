from __future__ import annotations

from typing import TYPE_CHECKING, cast

from stackemic.tooling.analysis.hovers import hover_for_position

from ..protocol import _line_character, _position, _text_document
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import HoverParams
    from pygls.lsp.server import LanguageServer


def register_hover_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature("textDocument/hover")
    def hover(params: HoverParams) -> dict[str, object] | None:
        uri = _text_document(params).uri
        result = workspace.analyses.get(uri)
        if not result:
            return None
        line, character = _line_character(_position(params))
        line, character = workspace.source_position(uri, line, character)
        return cast(dict[str, object] | None, hover_for_position(result.document, line, character))
