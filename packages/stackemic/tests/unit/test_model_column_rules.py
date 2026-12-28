"""Rules of a model table: declared columns, inherited columns, enum values, and one owner."""

from __future__ import annotations

import warnings
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic.autogenerate import render_python_code
from alembic.operations import ops
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    insert,
    select,
    update,
)
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm import Session as OrmSession
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.core.errors.mapping import normalize_exception
from stackemic.databases import SQLite
from stackemic.databases.migrations.components import render_item
from stackemic.tooling.testing.helpers import LifespanTestClient


class RuleAuthor(BaseModel):
    __tablename__ = "rule_authors"
    name: str


class RuleArticle(BaseModel):
    __tablename__ = "rule_articles"
    __enums__ = {"status": ["draft", "live"]}

    title: Mapped[str] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(String(80))
    forced: Mapped[str] = mapped_column(String(80), nullable=True)
    rank: Mapped[int] = mapped_column()
    author_id: Mapped[str] = mapped_column(ForeignKey("rule_authors.id"))
    slug: str = Column(String(40), unique=True, nullable=False, default="new")
    status: str = "draft"
    pinned: bool = False


class RuleArchivedArticle(RuleArticle):
    __tablename__ = "rule_archived_articles"
    __enums__ = {"status": ["draft", "live", "gone"]}
    reason: str


def test_mapped_column_takes_nullability_and_type_from_its_annotation() -> None:
    columns = RuleArticle.__table__.c

    assert columns.title.nullable is False
    assert columns.note.nullable is True
    assert columns.forced.nullable is True  # An explicit option wins.
    assert isinstance(columns.rank.type, Integer)
    assert columns.rank.nullable is False
    assert columns.author_id.nullable is False
    assert isinstance(columns.author_id.type, String)  # The type of the target column.


def test_a_child_table_keeps_the_inherited_column_definitions() -> None:
    parent, child = RuleArticle.__table__, RuleArchivedArticle.__table__

    for name in ("title", "note", "rank", "slug", "pinned"):
        assert repr(child.c[name].type) == repr(parent.c[name].type), name
        assert child.c[name].nullable is parent.c[name].nullable, name
    assert child.c.slug.default.arg == "new"
    assert child.c.pinned.default.arg is False
    assert [key.target_fullname for key in child.c.author_id.foreign_keys] == ["rule_authors.id"]
    unique = {item.name for item in child.constraints if isinstance(item, UniqueConstraint)}
    assert unique == {"uq_rule_archived_articles_slug"}
    # The child can still declare its own values.
    assert child.c.status.type.enums == ["draft", "live", "gone"]
    assert parent.c.status.type.enums == ["draft", "live"]


def test_two_models_on_one_table_warn_at_the_second_class() -> None:
    class First(BaseModel):
        __tablename__ = "rule_shared"
        name: str

    with pytest.warns(UserWarning, match=r"Second.*rule_shared.*First") as caught:

        class Second(BaseModel):
            __tablename__ = "rule_shared"
            other: str

    assert caught[0].filename == __file__
    assert First.__table__ is Second.__table__


def test_a_class_defined_again_or_a_subclass_does_not_warn() -> None:
    def define() -> type:
        class Reloaded(BaseModel):
            __tablename__ = "rule_reloaded"
            name: str

        return Reloaded

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        first, second = define(), define()

        class Extended(second):  # type: ignore[misc, valid-type]
            __tablename__ = "rule_reloaded"

    assert first is not second


class RuleArticles(Stack(RuleArticle)):
    @POST(auth=False)
    def add(self, status: str) -> dict[str, Any]:
        author = RuleAuthor(name="Ada")
        Session.add(author)
        Session.flush()
        Session.add(RuleArticle(title="t", rank=1, author_id=author.id, status=status))
        return {"added": status}

    @GET(auth=False)
    def statuses(self) -> list[str]:
        return [row.status for row in Session.query(RuleArticle).all()]


def test_an_unknown_enum_value_is_refused_on_write(tmp_path: Path) -> None:
    application = Stackemic(
        "enum-rules",
        stacks=[Stack(RuleAuthor), RuleArticles],
        database=SQLite(str(tmp_path / "enum.db")),
        mode="dev",
        project_root=tmp_path,
    )
    with LifespanTestClient(application.app, raise_server_exceptions=False) as client:
        refused = client.post("/rule_articles/add", json={"status": "bogus"})
        assert refused.status_code == 422, refused.text
        detail = refused.json()["detail"]
        assert detail["code"] == "invalid_enum_value"
        assert "draft" in detail["message"] and "live" in detail["message"]
        assert "INSERT" not in refused.text
        assert client.get("/rule_articles/statuses").json() == []


class RuleCountry(BaseModel):
    __tablename__ = "rule_countries"
    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    status: str = "draft"


class RuleOldCountry(RuleCountry):
    __tablename__ = "rule_old_countries"
    status = "live"


class RuleSeat(BaseModel):
    __tablename__ = "rule_seats"
    row: Mapped[int] = mapped_column(primary_key=True)
    place: Mapped[int] = mapped_column(primary_key=True)


class RuleOldSeat(RuleSeat):
    __tablename__ = "rule_old_seats"


def test_a_child_table_keeps_the_primary_key_of_its_parent() -> None:
    assert [column.name for column in RuleOldCountry.__table__.primary_key] == ["code"]
    assert "id" not in RuleOldCountry.__table__.c
    assert [column.name for column in RuleOldSeat.__table__.primary_key] == ["row", "place"]


def test_a_child_value_replaces_the_inherited_default() -> None:
    assert RuleOldCountry(code="su").status == "live"
    assert RuleOldCountry.__table__.c.status.default.arg == "live"
    assert RuleCountry(code="fr").status == "draft"
    assert RuleCountry.__table__.c.status.default.arg == "draft"


def test_a_nearer_mixin_replaces_the_inherited_column() -> None:
    class Overrides:
        code: Mapped[str] = mapped_column(String(9), primary_key=True)
        status: int | None

    class Mixed(Overrides, RuleCountry):
        __tablename__ = "rule_mixed_countries"

    columns = Mixed.__table__.c
    assert columns.code.type.length == 9
    assert isinstance(columns.status.type, Integer)
    assert columns.status.nullable is True
    assert columns.status.default is None
    assert Mixed(code="x").status is None


@pytest.mark.parametrize("abstract", [False, True])
def test_the_key_of_a_mixin_joins_a_declared_id(abstract: bool) -> None:
    """Without ``id`` in the key, a tenant could have one row only."""

    fields: dict[str, Any] = {
        "__module__": __name__,
        "__annotations__": {"id": Mapped[int]},
        "id": mapped_column(primary_key=True),
        **({"__abstract__": True} if abstract else {"__tablename__": "rule_keyed_parents"}),
    }
    parent = type("KeyedParent", (BaseModel,), fields)

    class Tenant:
        tenant: Mapped[str] = mapped_column(String(10), primary_key=True)

    order = type(
        "KeyedOrder",
        (Tenant, parent),
        {"__module__": __name__, "__tablename__": f"rule_keyed_orders_{abstract}"},
    )

    assert set(order.__table__.primary_key.columns.keys()) == {"id", "tenant"}


@pytest.mark.parametrize("abstract", [False, True])
def test_a_shared_base_gives_the_nullability_and_type_of_its_annotations(abstract: bool) -> None:
    fields = {
        "__module__": __name__,
        "__annotations__": {"tenant": Mapped[str], "rank": Mapped[int]},
        "tenant": mapped_column(String(40)),
        "rank": mapped_column(),
    }
    if abstract:
        base = type("AbstractBase", (BaseModel,), {**fields, "__abstract__": True})
        bases: tuple[type, ...] = (base,)
    else:
        bases = (type("Mixin", (), fields), BaseModel)

    first = type("SharedA", bases, {"__module__": __name__, "__tablename__": f"rule_a_{abstract}"})
    second = type("SharedB", bases, {"__module__": __name__, "__tablename__": f"rule_b_{abstract}"})

    for model in (first, second):
        assert model.__table__.c.tenant.nullable is False
        assert model.__table__.c.tenant.type.length == 40
        assert isinstance(model.__table__.c.rank.type, Integer)
        assert model.__table__.c.rank.nullable is False


def test_the_same_file_under_another_module_name_does_not_warn(tmp_path: Path) -> None:
    from stackemic.core.factories.dynamic import dynamic
    from stackemic.core.factories.import_cache import load_dynamic_stack

    source = tmp_path / "notes.py"
    text = (
        "from stackemic import BaseModel, Stack\n\n\n"
        "class Notes(Stack(BaseModel)):\n"
        '    __tablename__ = "rule_dynamic_notes"\n'
        "    name: str\n"
    )
    source.write_text(text)
    load_dynamic_stack(dynamic(str(source), "Notes"), str(source))
    source.write_text(text + "    extra: str\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        load_dynamic_stack(dynamic(str(source), "Notes"), str(source))


def test_reads_accept_any_text_for_an_enum_field(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'read.db'}")
    RuleAuthor.__table__.create(engine)
    RuleArticle.__table__.create(engine)
    with OrmSession(engine) as session:
        author = RuleAuthor(name="Ada")
        session.add(author)
        session.flush()
        session.add(RuleArticle(title="t", rank=1, author_id=author.id))
        session.commit()
        status = RuleArticle.status
        for condition, count in (
            (status.like("dr%"), 1),
            (status.contains("raf"), 1),
            (status.startswith("live"), 0),
            (status == "unknown", 0),
            (status.in_(["unknown", "draft"]), 1),
        ):
            assert len(session.scalars(select(RuleArticle).where(condition)).all()) == count
        assert session.scalar(select(status + "!")) == "draft!"

        article = session.scalars(select(RuleArticle)).one()
        article.status = "bogus"
        with pytest.raises(StatementError, match="'bogus' is not among .*draft, live"):
            session.flush()


@pytest.mark.parametrize(
    "write",
    [
        lambda session, author: session.bulk_save_objects(
            [RuleArticle(title="t", rank=1, author_id=author, status="bogus")]
        ),
        lambda session, author: session.execute(
            insert(RuleArticle).values(title="t", rank=1, author_id=author, status="bogus")
        ),
        lambda session, author: session.execute(update(RuleArticle).values(status="bogus")),
    ],
    ids=["bulk", "insert", "update"],
)
def test_no_kind_of_write_stores_an_unknown_enum_value(tmp_path: Path, write: Any) -> None:
    """A stored value outside the list makes each later read of the row fail."""
    engine = create_engine(f"sqlite:///{tmp_path / 'write.db'}")
    RuleAuthor.__table__.create(engine)
    RuleArticle.__table__.create(engine)
    with OrmSession(engine) as session:
        author = RuleAuthor(name="Ada")
        session.add(author)
        session.flush()
        session.add(RuleArticle(title="t", rank=1, author_id=author.id))
        session.commit()
        with pytest.raises(StatementError, match="'bogus' is not among") as caught:
            write(session, author.id)
        session.rollback()
        assert [row.status for row in session.scalars(select(RuleArticle))] == ["draft"]
    route = SimpleNamespace(id="Rules.write")
    assert normalize_exception(caught.value, route, {}, None).failure_code == "invalid_enum_value"


def test_a_revision_names_only_the_database_type_of_an_enum_field() -> None:
    operation = ops.CreateTableOp.from_table(RuleArticle.__table__)
    text = render_python_code(ops.UpgradeOps([operation]), render_item=render_item)
    assert "sa.Enum('draft', 'live', name='status_enum')" in text
    assert "ModelEnum" not in text


class RulePlainState(Enum):
    OPEN = "open"


def test_a_plain_enum_member_is_not_text() -> None:
    with pytest.raises(RuntimeError, match="'state' has the type RulePlainState"):

        class RulePlain(BaseModel):
            __tablename__ = "rule_plain_states"
            state: RulePlainState
            __enums__ = {"state": ["open"]}

        Stack(RulePlain)


def test_enum_values_need_a_text_field() -> None:
    with pytest.raises(
        RuntimeError, match="'level' has the type int, but __enums__ values are str"
    ):

        class RuleLevel(BaseModel):
            __tablename__ = "rule_levels"
            level: int = 1
            __enums__ = {"level": [1, 2]}

        Stack(RuleLevel)


class RuleKeyMixin:
    code: Mapped[str] = mapped_column(String(3), primary_key=True)


class RuleKeyBase(BaseModel):
    __abstract__ = True
    code: Mapped[str] = mapped_column(String(3), primary_key=True)


class RuleOwnId:
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class RuleKeyed(BaseModel):
    __tablename__ = "rule_keyed"
    code: Mapped[str] = mapped_column(String(3), primary_key=True)


def _keys(name: str, *bases: type, **attributes: Any) -> list[str]:
    annotations = attributes.pop("annotations", {})
    body = {"__tablename__": name, "__module__": __name__, "__annotations__": annotations}
    model = type(name.title().replace("_", ""), bases, {**body, **attributes})
    Stack(model)
    return [column.name for column in model.__table__.primary_key]


@pytest.mark.parametrize(
    ("bases", "attributes", "keys"),
    [
        ((RuleKeyMixin, BaseModel), {}, ["code"]),
        ((RuleKeyBase,), {}, ["code"]),
        ((RuleKeyed,), {}, ["code"]),
        ((RuleOwnId, RuleKeyed), {}, ["id", "code"]),
        ((RuleKeyed,), {"annotations": {"code": str}}, ["id"]),
        ((RuleKeyed,), {"code": None}, ["id"]),
    ],
    ids=["mixin", "abstract", "mapped", "own-id", "redeclared", "removed"],
)
def test_the_framework_id_leaves_only_when_another_key_stays(
    request: pytest.FixtureRequest, bases: tuple[type, ...], attributes: dict[str, Any], keys: Any
) -> None:
    name = f"rule_key_{request.node.callspec.id.replace('-', '_')}"
    assert sorted(_keys(name, *bases, **attributes)) == sorted(keys)


def test_a_lookup_error_of_a_custom_type_is_not_an_enum_refusal() -> None:
    failure = StatementError("bind", "SELECT 1", {}, KeyError("mid"))
    route = SimpleNamespace(id="Rules.read")
    assert normalize_exception(failure, route, {}, None).failure_code != "invalid_enum_value"
