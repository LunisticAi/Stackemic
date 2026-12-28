from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.semantic_tokens import semantic_tokens_for_result
from stackemic.tooling.analysis.source_index import index_source


def test_semantic_tokens_capture_stackemics() -> None:
    source = """from stackemic import BaseModel, Stack, GET, Session

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET("/users")
    def list(self, name: str):
        return Session.query(User).all()
"""
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/token_source.py"), source)
    tokens = semantic_tokens_for_result(result.document)

    token_types = {token.token_type for token in tokens}
    assert "class" in token_types
    assert "property" in token_types
    assert "function" in token_types
    assert "parameter" in token_types
    assert "variable" in token_types

    class_token = next(token for token in tokens if token.token_type == "class")
    assert class_token.range.start_line == 3


def test_semantic_tokens_capture_authored_method_contract_modifiers() -> None:
    source = """
from stackemic import BaseModel, GET, POST, Session

class User(BaseModel):
    name: str

    @GET("/users")
    def list(self, name, limit: int):
        return Session.execute("SELECT 1")

    @POST("/users/bulk")
    def bulk_create(self, name):
        return Session.query(User).all()
"""
    snapshot = MetadataSnapshot(
        config={},
        models={
            "tests.tokens:User": MetadataModel(
                name="User",
                module="tests.tokens",
                tablename="users",
                route_base="users",
                fields=(MetadataField(name="name", type="str"),),
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="tests.tokens:User",
            ),
            MetadataRoute(
                id="User:POST:/users/bulk",
                owner="User",
                path="/users/bulk",
                http_method="POST",
                method_name="bulk_create",
                authored_route="users/bulk",
                owner_id="tests.tokens:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        index_source(Path("/tmp/tokens.py"), source),
        snapshot,
        source_module="tests.tokens",
    )
    tokens = semantic_tokens_for_result(document)
    modifiers = {modifier for token in tokens for modifier in token.modifiers}
    assert "fieldParam" in modifiers
    assert "externalParam" in modifiers
    assert "unsupportedOperation" not in modifiers
    assert "blockedMode" not in modifiers
    assert "explicitOverride" not in modifiers
    assert "methodState" not in modifiers


_EDITOR_SOURCE = """from stackemic import GET, POST, BaseModel, Session, Stack


class Café(Stack(BaseModel)):
    __tablename__ = "items"

    id: int
    name: str

    @POST
    def create(self, name) -> BaseModel:
        item = Café(name=name)
        Session.add(item)
        Session.commit()
        return item

    @GET("/all", policies=["public"])
    async def list_all(self) -> list[BaseModel]:
        return Session.query(Café).all()
"""


def _token_texts(source: str, tokens) -> list[tuple[str, str]]:
    lines = source.splitlines()
    texts = []
    for token in tokens:
        line = lines[token.range.start_line - 1].encode("utf-8")
        texts.append(
            (
                line[token.range.start_col : token.range.end_col].decode("utf-8"),
                token.token_type,
            )
        )
    return texts


def test_semantic_tokens_cover_identifiers_not_statements() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/editor_tokens.py"), _EDITOR_SOURCE)
    tokens = semantic_tokens_for_result(result.document)

    texts = _token_texts(_EDITOR_SOURCE, tokens)
    assert ("Café", "class") in texts
    assert ("create", "function") in texts
    assert ("list_all", "function") in texts
    assert ("POST", "function") in texts
    assert ("GET", "function") in texts
    assert ("__tablename__", "variable") in texts
    assert ('"/all"', "string") in texts
    assert texts.count(("Session", "variable")) == 3
    for text, token_type in texts:
        assert text.isidentifier() or text.startswith(('"', "[")), (text, token_type)


def test_semantic_tokens_are_single_line_sorted_and_disjoint() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    result = analyzer.analyze_source(Path("/tmp/editor_tokens.py"), _EDITOR_SOURCE)
    tokens = semantic_tokens_for_result(result.document)

    positions = [
        (token.range.start_line, token.range.start_col, token.range.end_col) for token in tokens
    ]
    assert positions == sorted(positions)
    for token in tokens:
        assert token.range.start_line == token.range.end_line, token
        assert token.range.end_col > token.range.start_col, token
    for previous, current in zip(positions, positions[1:], strict=False):
        if previous[0] == current[0]:
            assert current[1] >= previous[2], (previous, current)
