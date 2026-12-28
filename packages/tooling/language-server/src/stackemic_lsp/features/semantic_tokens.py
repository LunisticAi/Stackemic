from __future__ import annotations

from typing import TYPE_CHECKING

from lsprotocol.types import SemanticTokensLegend
from stackemic.tooling.analysis.semantic_tokens import semantic_tokens_for_result

from ..protocol import (
    SEMANTIC_TOKEN_MODIFIERS,
    SEMANTIC_TOKEN_TYPES,
    _path_for_uri,
    _text_document,
    semantic_tokens_to_lsp,
)
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import SemanticTokensParams
    from pygls.lsp.server import LanguageServer


def register_semantic_tokens_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature(
        "textDocument/semanticTokens/full",
        options=SemanticTokensLegend(
            token_types=list(SEMANTIC_TOKEN_TYPES),
            token_modifiers=list(SEMANTIC_TOKEN_MODIFIERS),
        ),
    )
    def semantic_tokens(params: SemanticTokensParams) -> dict[str, list[int]]:
        uri = _text_document(params).uri
        result = workspace.analyses.get(uri)
        if not result:
            cached_text = workspace.documents.get(uri)
            if cached_text is None:
                return {"data": []}
            path = _path_for_uri(uri)
            result = workspace.analyzer.analyze_source(path, cached_text)
            workspace.analyses[uri] = result
        tokens = semantic_tokens_for_result(result.document)
        return semantic_tokens_to_lsp(tokens, workspace.documents.get(uri, ""))
