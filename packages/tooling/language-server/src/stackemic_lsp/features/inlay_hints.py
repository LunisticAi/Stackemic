from __future__ import annotations

from typing import TYPE_CHECKING

from stackemic.tooling.analysis.inlay_hints import inlay_hints_for_result

from ..protocol import _text_document, source_position_to_lsp
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import InlayHintParams
    from pygls.lsp.server import LanguageServer


# LSP `InlayHintKind`: 1 is Type and 2 is Parameter. Other hints carry no kind.
_LSP_HINT_KINDS = {"type": 1, "parameter": 2}


def register_inlay_hint_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature("textDocument/inlayHint")
    def inlay_hints(params: InlayHintParams) -> list[dict[str, object]]:
        uri = _text_document(params).uri
        result = workspace.analyses.get(uri)
        if not result:
            return []
        source = workspace.documents.get(uri, "")
        return [
            {
                "position": source_position_to_lsp(hint.line, hint.character, source),
                "label": hint.label,
                **({"kind": _LSP_HINT_KINDS[hint.kind]} if hint.kind in _LSP_HINT_KINDS else {}),
                "paddingLeft": hint.padding_left,
                "paddingRight": hint.padding_right,
            }
            for hint in inlay_hints_for_result(result.document, source)
        ]
