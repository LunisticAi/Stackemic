"""Any model chooses its id: the nearest declaration decides the column."""

from __future__ import annotations

import textwrap
import uuid
from typing import Any

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session as SqlAlchemySession
from sqlalchemy.schema import CreateTable
from stackemic import BaseModel, Stack
from stackemic.core.schema.field_metadata import model_field_contracts
from stackemic.schema import Integer, Mapped, String, UUIDType, mapped_column


class IntegerBase(BaseModel):
    id: int
    tenant: str


class UuidBase(BaseModel):
    id: uuid.UUID


class PrefixedBase(BaseModel):
    id: Mapped[str] = mapped_column(
        String(40), primary_key=True, default=lambda: f"usr_{uuid.uuid4().hex}"
    )


class CodeBase(BaseModel):
    code: Mapped[str] = mapped_column(String(10), primary_key=True)


class IntegerChild(IntegerBase):
    __tablename__ = "id_types_integer_child"
    name: str


class IntegerStack(Stack(IntegerBase)):  # type: ignore[misc]
    __tablename__ = "id_types_integer_stack"
    name: str


class UuidChild(UuidBase):
    __tablename__ = "id_types_uuid_child"
    name: str


class UuidStack(Stack(UuidBase)):  # type: ignore[misc]
    __tablename__ = "id_types_uuid_stack"
    name: str


class PrefixedChild(PrefixedBase):
    __tablename__ = "id_types_prefixed_child"
    name: str


class PrefixedStack(Stack(PrefixedBase)):  # type: ignore[misc]
    __tablename__ = "id_types_prefixed_stack"
    name: str


class CodeChild(CodeBase):
    __tablename__ = "id_types_code_child"
    name: str


class CodeStack(Stack(CodeBase)):  # type: ignore[misc]
    __tablename__ = "id_types_code_stack"
    name: str


class IntegerAgain(UuidBase):
    """A model redeclares the id of its base."""

    __tablename__ = "id_types_integer_again"
    id: int
    name: str


class NearestBase(UuidBase):
    id: int


class NearestChild(NearestBase):
    __tablename__ = "id_types_nearest_child"
    name: str


class TextChild(BaseModel):
    __tablename__ = "id_types_text_child"
    id: str
    name: str


class ReferenceModel(BaseModel):
    __tablename__ = "id_types_reference"
    ref: uuid.UUID
    other: uuid.UUID | None


class MappedUuid(BaseModel):
    __tablename__ = "id_types_mapped_uuid"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    parent: Mapped[uuid.UUID | None] = mapped_column(nullable=True)


class MappedInteger(Stack(BaseModel)):  # type: ignore[misc]
    __tablename__ = "id_types_mapped_integer"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: str


def _keys(model: Any) -> list[tuple[str, type]]:
    return [
        (column.name, column.type.python_type) for column in model.__table__.primary_key.columns
    ]


def _saved(model: Any, **values: Any) -> Any:
    engine = create_engine("sqlite://")
    model.__table__.create(engine)
    try:
        with SqlAlchemySession(engine) as session:
            row = model(**values)
            session.add(row)
            session.commit()
            session.expunge_all()
            return session.execute(select(model)).scalar_one()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (IntegerChild, [("id", int)]),
        (IntegerStack, [("id", int)]),
        (UuidChild, [("id", uuid.UUID)]),
        (UuidStack, [("id", uuid.UUID)]),
        (PrefixedChild, [("id", str)]),
        (PrefixedStack, [("id", str)]),
        (CodeChild, [("code", str)]),
        (CodeStack, [("code", str)]),
        (IntegerAgain, [("id", int)]),
        (NearestChild, [("id", int)]),
        (TextChild, [("id", str)]),
        (MappedUuid, [("id", uuid.UUID)]),
        (MappedInteger, [("id", int)]),
    ],
)
def test_the_nearest_declaration_decides_the_key(model: Any, expected: Any) -> None:
    assert _keys(model) == expected


@pytest.mark.parametrize("model", [IntegerChild, IntegerStack])
def test_a_table_gets_every_field_of_its_app_base(model: Any) -> None:
    names = [column.name for column in model.__table__.columns]
    assert names == ["id", "tenant", "name", "created_at", "updated_at"]


@pytest.mark.parametrize("model", [IntegerChild, IntegerStack, IntegerAgain, NearestChild])
def test_the_database_generates_an_integer_id(model: Any) -> None:
    values = {"tenant": "t"} if "tenant" in model.__table__.c else {}
    assert _saved(model, name="a", **values).id == 1


@pytest.mark.parametrize("model", [UuidChild, UuidStack])
def test_a_uuid_id_is_generated_and_read_as_a_uuid(model: Any) -> None:
    assert isinstance(_saved(model, name="a").id, uuid.UUID)


@pytest.mark.parametrize("model", [UuidChild, UuidStack])
def test_a_given_uuid_id_is_kept(model: Any) -> None:
    key = uuid.uuid4()
    assert _saved(model, id=key, name="a").id == key


@pytest.mark.parametrize("model", [PrefixedChild, PrefixedStack])
def test_the_default_of_a_base_id_applies_to_its_children(model: Any) -> None:
    assert _saved(model, name="a").id.startswith("usr_")


def test_children_do_not_share_the_column_of_their_base() -> None:
    assert PrefixedChild.__table__.c.id is not PrefixedStack.__table__.c.id
    assert PrefixedChild.__table__.c.id.table is PrefixedChild.__table__


def test_a_text_id_without_a_value_names_the_fix() -> None:
    with pytest.raises(ValueError, match=r"TextChild\.id has no value.*default"):
        _saved(TextChild, name="a")


def test_a_text_id_with_a_value_is_saved() -> None:
    assert _saved(TextChild, id="usr_1", name="a").id == "usr_1"


def test_a_missing_text_key_with_another_name_names_the_fix() -> None:
    with pytest.raises(ValueError, match=r"CodeChild\.code has no value"):
        _saved(CodeChild, name="a")


def test_a_uuid_field_keeps_uuid_values() -> None:
    ref = uuid.uuid4()
    row = _saved(ReferenceModel, ref=ref, other=None)
    assert (row.ref, row.other) == (ref, None)
    assert isinstance(row.id, str)


@pytest.mark.parametrize(
    ("dialect", "expected"),
    [(sqlite.dialect(), "ref VARCHAR(36) NOT NULL"), (postgresql.dialect(), "ref UUID NOT NULL")],
)
def test_the_database_selects_the_storage_of_a_uuid(dialect: Any, expected: str) -> None:
    assert expected in str(CreateTable(ReferenceModel.__table__).compile(dialect=dialect))


def test_a_uuid_column_finds_a_row_that_was_stored_as_text() -> None:
    key = uuid.uuid4()
    engine = create_engine("sqlite://")
    table = ReferenceModel.__table__
    table.create(engine)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    f"INSERT INTO {table.name} (id, ref, created_at, updated_at) "
                    "VALUES ('a', :ref, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                ),
                {"ref": str(key)},
            )
            assert connection.execute(select(table.c.ref).where(table.c.ref == key)).scalar() == key
            assert (
                connection.execute(select(table.c.ref).where(table.c.ref == str(key))).scalar()
                == key
            )
    finally:
        engine.dispose()


def test_alembic_finds_no_change_in_a_text_uuid_column_and_renders_a_public_type() -> None:
    from alembic.autogenerate import compare_metadata, render_python_code
    from alembic.autogenerate.api import AutogenContext
    from alembic.migration import MigrationContext
    from alembic.operations import ops
    from sqlalchemy import Column, MetaData, Table
    from stackemic.databases.migrations.components import render_item

    stored, declared = MetaData(), MetaData()
    Table("rows", stored, Column("ref", String(36), primary_key=True))
    table = Table("rows", declared, Column("ref", UUIDType(), primary_key=True))
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as connection:
            stored.create_all(connection)
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            assert compare_metadata(context, declared) == []
            imports: set[str] = set()
            autogenerate = AutogenContext(context, declared, opts={"render_item": render_item})
            autogenerate.imports = imports
            code = render_python_code(
                ops.UpgradeOps(ops=[ops.CreateTableOp.from_table(table)]),
                render_item=render_item,
                migration_context=context,
            )
    finally:
        engine.dispose()
    assert "stackemic.schema.UUIDType()" in code
    render_item("type", UUIDType(), autogenerate)
    assert imports == {"import stackemic.schema"}


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (IntegerChild, (int, False)),
        (UuidChild, (uuid.UUID, True)),
        (TextChild, (str, False)),
    ],
)
def test_the_field_contract_describes_the_inherited_id(model: Any, expected: Any) -> None:
    contract = model_field_contracts(model)["id"]
    assert (contract.python_type, contract.has_default) == expected
    declared = model.__fields__["id"]
    assert (declared["python_type"], declared["has_default"]) == expected


def test_the_default_id_contract_stays_text() -> None:
    contract = model_field_contracts(ReferenceModel)["id"]
    assert (contract.python_type, contract.has_default) == (str, True)


def test_a_model_without_postponed_annotations_follows_the_same_rule() -> None:
    namespace: dict[str, Any] = {"__name__": "id_types_eager_annotations"}
    source = textwrap.dedent(
        """
        from stackemic import BaseModel

        class EagerBase(BaseModel):
            id: int

        class EagerChild(EagerBase):
            __tablename__ = "id_types_eager_child"
            name: str
        """
    )
    exec(compile(source, "<eager>", "exec", dont_inherit=True), namespace)
    child = namespace["EagerChild"]
    assert _keys(child) == [("id", int)]
    assert child.__fields__["id"]["has_default"] is False


def test_an_integer_key_column_is_an_integer_in_the_database() -> None:
    assert isinstance(IntegerChild.__table__.c.id.type, Integer)
    assert inspect(IntegerChild).primary_key[0].autoincrement == "auto"


def test_a_mapped_column_without_a_type_takes_the_type_of_its_annotation() -> None:
    key, parent = uuid.uuid4(), uuid.uuid4()
    row = _saved(MappedUuid, id=key, parent=parent)
    assert (row.id, row.parent) == (key, parent)
    with pytest.raises(ValueError, match=r"MappedUuid\.id has no value"):
        _saved(MappedUuid)


def test_type_checkers_accept_an_id_of_any_type() -> None:
    """Pyright refuses a subclass that redeclares a ``str`` id with another type."""
    import ast
    import inspect as python_inspect

    tree = ast.parse(textwrap.dedent(python_inspect.getsource(BaseModel)))
    checked = [
        statement
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING"
        for statement in node.body
        if isinstance(statement, ast.AnnAssign)
    ]
    assert [ast.unparse(statement) for statement in checked] == ["id: Any"]
