"""App graph hints: placement and content, with and without loaded metadata.

The runtime contract test checks a real application end to end; these tests cover the
rules on hand-written facts.
"""

from __future__ import annotations

from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.hovers import hover_for_position
from stackemic.tooling.analysis.inlay_hints import inlay_hints_for_result
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """from stackemic import BaseModel, GET, POST, Session, Stack

from .reactions import Reactions


class User(Stack(BaseModel)):
    __tablename__ = "users"

    name: str

    @GET("{user_id}")
    def find(self, user_id, limit: int = 10) -> BaseModel:
        return Session.query(User).get(user_id)

    @POST
    def rename(self, name) -> BaseModel:
        user = User(name=name)
        Session.add(user)
        Reactions.notify(user.name)
        return user
"""


def _metadata() -> MetadataSnapshot:
    return MetadataSnapshot(
        config={},
        models={
            "shop.users:User": MetadataModel(
                name="User",
                module="shop.users",
                tablename="users",
                route_base="users",
                fields=(MetadataField(name="name", type="str"),),
            ),
            "shop.reactions:Reactions": MetadataModel(
                name="Reactions",
                module="shop.reactions",
                tablename="reactions",
                route_base="reactions",
            ),
        },
        routes=(
            MetadataRoute(
                id="find",
                owner="User",
                path="/api/users/{user_id}",
                http_method="GET",
                method_name="find",
                owner_id="shop.users:User",
                type_info={"return_type": "<class 'shop.users.User'>"},
                options={"policies": {"auth": {"enabled": True, "required": True}}},
            ),
            MetadataRoute(
                id="rename",
                owner="User",
                path="/api/users/rename",
                http_method="POST",
                method_name="rename",
                owner_id="shop.users:User",
                type_info={"return_type": "<class 'stackemic.core.models.base.BaseModel'>"},
            ),
            MetadataRoute(
                id="notify",
                owner="Reactions",
                path="/api/reactions/notify",
                http_method="POST",
                method_name="notify",
                owner_id="shop.reactions:Reactions",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )


def _document():
    return reconcile_source_metadata(
        index_source(Path("/tmp/shop/users.py"), SOURCE),
        _metadata(),
        source_module="shop.users",
    )


def _hints(document) -> list[tuple[str, str]]:
    lines = SOURCE.splitlines()
    return [
        (lines[hint.line].strip(), hint.label) for hint in inlay_hints_for_result(document, SOURCE)
    ]


def test_routes_sit_after_their_decorator_with_auth_when_required() -> None:
    hints = _hints(_document())

    assert ('@GET("{user_id}")', "/api/users/{user_id} · auth required") in hints
    assert ("@POST", "/api/users/rename") in hints
    assert not any(label.startswith(("GET ", "POST ")) for _, label in hints)


def test_parameters_show_their_role_after_the_parameter() -> None:
    document = _document()
    lines = SOURCE.splitlines()
    find_line = next(index for index, text in enumerate(lines) if "def find(" in text)
    hints = {
        (hint.character, hint.label)
        for hint in inlay_hints_for_result(document, SOURCE)
        if hint.line == find_line
    }
    text = lines[find_line].encode("utf-8")

    assert (text.index(b"self") + 4, ": EndpointContext") in hints
    assert (text.index(b"user_id") + len(b"user_id"), " [path]") in hints
    assert (text.index(b"int") + 3, "[query]") in hints


def test_the_resolved_return_shows_only_when_it_adds_information() -> None:
    hints = _hints(_document())

    assert ("def find(self, user_id, limit: int = 10) -> BaseModel:", "→ User") in hints
    assert not any(label.startswith("→ BaseModel") for _, label in hints)


def test_session_operations_and_calls_to_other_stacks_name_their_target() -> None:
    hints = _hints(_document())

    assert ("return Session.query(User).get(user_id)", "select users") in hints
    assert ("Session.add(user)", "insert users") in hints
    assert ("Reactions.notify(user.name)", "→ Reactions · POST /api/reactions/notify") in hints


def test_calls_have_hovers_for_their_target() -> None:
    document = _document()
    lines = SOURCE.splitlines()

    def hover_at(needle: str) -> str | None:
        line = next(index for index, text in enumerate(lines) if needle in text)
        hover = hover_for_position(document, line, lines[line].index(needle) + 1)
        return hover["contents"]["value"] if hover else None

    assert hover_at("Reactions.notify").startswith("### `POST /api/reactions/notify`")
    assert "insert into table `users`" in hover_at("Session.add")


def test_without_metadata_only_source_facts_show() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path("/tmp/no-graph")))
    result = analyzer.analyze_source(Path("/tmp/no-graph/users.py"), SOURCE)
    hints = _hints(result.document)

    assert ("class User(Stack(BaseModel)):", "users · 2 endpoints") in hints
    assert ("return Session.query(User).get(user_id)", "select users") in hints
    assert ("Session.add(user)", "insert users") in hints
    labels = [label for _, label in hints]
    assert not any(label.startswith("/") or label.startswith("→") for label in labels)
    assert "unresolved" not in " ".join(labels)


def test_one_summary_per_line_and_every_hint_inside_the_document() -> None:
    hints = inlay_hints_for_result(_document(), SOURCE)
    lines = SOURCE.splitlines()

    summary_lines = [hint.line for hint in hints if hint.kind == "status"]
    assert len(summary_lines) == len(set(summary_lines))
    for hint in hints:
        assert hint.character <= len(lines[hint.line].encode("utf-8"))


ROOT_VERBS = """from stackemic import BaseModel, Session, Stack


class Users(Stack(BaseModel)):
    __tablename__ = "users"

    def get(self, status: str | None = None) -> list[BaseModel]:
        query = Session.query(Users)
        return query.all()
"""


def test_a_method_named_after_its_http_verb_shows_its_route_on_the_signature() -> None:
    metadata = MetadataSnapshot(
        config={},
        models={
            "shop.users:Users": MetadataModel(
                name="Users", module="shop.users", tablename="users", route_base="users"
            )
        },
        routes=(
            MetadataRoute(
                id="list",
                owner="Users",
                path="/api/users",
                http_method="GET",
                method_name="get",
                owner_id="shop.users:Users",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        index_source(Path("/tmp/shop/users.py"), ROOT_VERBS), metadata, source_module="shop.users"
    )
    lines = ROOT_VERBS.splitlines()
    hints = [
        (lines[hint.line].strip(), hint.label)
        for hint in inlay_hints_for_result(document, ROOT_VERBS)
    ]

    assert ("def get(self, status: str | None = None) -> list[BaseModel]:", "/api/users") in hints
    assert not any(text == "return query.all()" for text, _ in hints)
