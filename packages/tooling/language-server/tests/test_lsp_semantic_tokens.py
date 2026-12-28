from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.semantic_tokens import semantic_tokens_for_result
from stackemic.tooling.analysis.types import SemanticToken, SourceRange
from stackemic_lsp.protocol import SEMANTIC_TOKEN_TYPES, semantic_tokens_to_lsp


def test_semantic_tokens_to_lsp_encodes_delta_ranges() -> None:
    tokens = (
        SemanticToken(
            range=SourceRange(
                path=Path("/tmp/x.py"), start_line=1, start_col=0, end_line=1, end_col=3
            ),
            token_type="class",
            modifiers=("stackemic", "fieldParam"),
        ),
        SemanticToken(
            range=SourceRange(
                path=Path("/tmp/x.py"), start_line=1, start_col=4, end_line=1, end_col=8
            ),
            token_type="property",
            modifiers=("stackemic",),
        ),
    )
    result = semantic_tokens_to_lsp(tokens)
    assert result["data"] == [0, 0, 3, 0, 65, 0, 4, 4, 1, 1]


def test_lsp_semantic_tokens_handler_payload_shape() -> None:
    source = """from stackemic import BaseModel, Stack, GET, Session

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET("/users")
    def list(self, name: str):
        return Session.query(User).all()
"""
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/handler.py"), source)
    payload = semantic_tokens_to_lsp(semantic_tokens_for_result(result.document))

    assert isinstance(payload["data"], list)
    assert payload["data"]
    assert len(payload["data"]) % 5 == 0


def test_plugin_option_semantic_token_uses_option_name_range() -> None:
    source = """from stackemic import BaseModel, Stack

class AuditPlugin:
    name = "audit"
    include_archived: bool


class User(Stack(BaseModel, plugins=[AuditPlugin(include_archived=True)])):
    pass
"""
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/plugin_tokens.py"), source)
    tokens = semantic_tokens_for_result(result.document)
    plugin_option = next(
        token for token in tokens if token.token_type == "parameter" and token.range.start_line == 8
    )
    line = source.splitlines()[plugin_option.range.start_line - 1]
    assert line[plugin_option.range.start_col : plugin_option.range.end_col] == "include_archived"


def test_encoded_tokens_decode_to_identifiers_in_utf16() -> None:
    from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
    from stackemic.tooling.analysis.semantic_tokens import semantic_tokens_for_result

    source = (
        "from stackemic import GET, BaseModel, Session, Stack\n"
        "\n"
        "class Café(Stack(BaseModel)):\n"
        "    @GET\n"
        "    def résumé(self):\n"
        "        return Session.query(Café).all()\n"
    )
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/utf16_tokens.py"), source)
    data = semantic_tokens_to_lsp(semantic_tokens_for_result(result.document), source)["data"]

    lines = source.splitlines()
    decoded = []
    line = character = 0
    for index in range(0, len(data), 5):
        delta_line, delta_start, length, token_type, _ = data[index : index + 5]
        line += delta_line
        character = character + delta_start if delta_line == 0 else delta_start
        utf16 = lines[line].encode("utf-16-le")
        text = utf16[character * 2 : (character + length) * 2].decode("utf-16-le")
        decoded.append((text, SEMANTIC_TOKEN_TYPES[token_type]))
    assert ("Café", "class") in decoded
    assert ("résumé", "function") in decoded
    assert ("GET", "function") in decoded
    assert ("Session", "variable") in decoded
