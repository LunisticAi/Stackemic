from __future__ import annotations

from datetime import datetime

import pytest
from stackemic import GET, BaseModel, Constellation, Constellation_factory
from stackemic.schema import Column, DateTime, Mapped, String, Text, mapped_column


def test_reusable_base_model_without_tablename_is_not_mapped():
    class ReusableThing(BaseModel):
        id: int

        @GET("")
        def ping(self):
            return {"ok": True}

    assert not hasattr(ReusableThing, "__table__")


def test_concrete_base_model_with_local_identity_and_table_maps():
    class DefaultThing(BaseModel):
        __tablename__ = "default_things"
        id: int
        name: str

    assert hasattr(DefaultThing, "__table__")
    assert "id" in DefaultThing.__fields__


def test_concrete_base_model_with_inherited_identity_maps():
    class DefaultIdentityThing(BaseModel):
        __tablename__ = "default_identity_things"
        name: str

    assert hasattr(DefaultIdentityThing, "__table__")
    assert "id" in DefaultIdentityThing.__fields__
    assert [column.name for column in DefaultIdentityThing.__table__.primary_key.columns] == ["id"]


def test_default_base_model_maps_uuid_identity_and_timestamps():
    class DefaultAuditThing(BaseModel):
        __tablename__ = "default_audit_things"
        name: str

    table = DefaultAuditThing.__table__

    assert [column.name for column in table.primary_key.columns] == ["id"]
    assert table.c.id.type.length == 36
    assert table.c.id.default is not None
    assert callable(table.c.id.default.arg)
    assert "created_at" in table.c
    assert table.c.created_at.default is not None
    assert callable(table.c.created_at.default.arg)
    assert "updated_at" in table.c
    assert table.c.updated_at.onupdate is not None
    assert callable(table.c.updated_at.onupdate.arg)


def test_reusable_base_fields_materialize_without_id_special_case():
    class ReusableDefaults(BaseModel):
        token: str
        payload_json: str = Column(Text, default="{}", nullable=False)

    class ConcreteReusableDefaults(ReusableDefaults):
        __tablename__ = "concrete_reusable_defaults"
        name: str

    table = ConcreteReusableDefaults.__table__

    assert "id" in table.c
    assert "created_at" in table.c
    assert "updated_at" in table.c
    assert "token" in table.c
    assert "payload_json" in table.c
    assert table.c.payload_json.default.arg == "{}"


def test_concrete_base_model_with_mapped_non_id_primary_key_maps():
    class NamedThing(BaseModel):
        __tablename__ = "named_things"
        name: Mapped[str] = mapped_column(String(64), primary_key=True)
        title: Mapped[str] = mapped_column(String(255), nullable=False)

    assert hasattr(NamedThing, "__table__")
    assert [column.name for column in NamedThing.__table__.primary_key.columns] == ["name"]
    assert NamedThing.__table__.c.name.primary_key is True


def test_concrete_subclass_with_concrete_identity_maps():
    class ReusableThing(BaseModel):
        id: int

    class ConcreteThing(ReusableThing):
        __tablename__ = "concrete_things"
        id: int
        name: str

    assert hasattr(ConcreteThing, "__table__")
    assert "id" in ConcreteThing.__fields__


def test_constellation_maps_after_template_resolution_without_abstract():
    class UserVersions(Constellation):
        __tablename__ = "{primary_table}_versions"
        id: int
        name: str

    class User(BaseModel):
        __tablename__ = "users"
        id: int

    assert not hasattr(UserVersions, "__table__")
    assert UserVersions.__tablename__ == "{primary_table}_versions"

    composed = Constellation_factory(User, UserVersions)
    assert UserVersions.__tablename__ == "users_versions"
    assert hasattr(UserVersions, "__table__")
    assert UserVersions.__table__.name == "users_versions"
    assert not hasattr(composed, "__table__")


def test_concrete_model_without_effective_identity_after_override_fails_fast():
    with pytest.raises(
        RuntimeError,
        match=r"Concrete BaseModel BrokenIdentity must expose id through BaseModel or an explicit override\.",
    ):

        class BrokenIdentity(BaseModel):  # noqa: B018
            __tablename__ = "broken_identity"
            id = None


def _column_names(model: type) -> list[str]:
    return [column.name for column in model.__table__.columns]


def test_declared_id_column_order_matches_for_plain_and_stack_tables():
    from stackemic import Stack
    from stackemic.schema import PrimaryKeyConstraint

    class DeclaredIdStackTable(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = "declared_id_order_stack"
        id: Mapped[str] = mapped_column(String(32), nullable=False)
        epoch: Mapped[str] = mapped_column(String(64), nullable=False)
        __constraints__ = [PrimaryKeyConstraint("id", name="pk_declared_id_order_stack")]

    class DeclaredIdPlainTable(BaseModel):
        __tablename__ = "declared_id_order_plain"
        id: Mapped[str] = mapped_column(String(32), nullable=False)
        epoch: Mapped[str] = mapped_column(String(64), nullable=False)
        __constraints__ = [PrimaryKeyConstraint("id", name="pk_declared_id_order_plain")]

    expected = ["id", "epoch", "created_at", "updated_at"]
    assert _column_names(DeclaredIdStackTable) == expected
    assert _column_names(DeclaredIdPlainTable) == expected


def test_inherited_id_column_order_matches_for_plain_and_stack_tables():
    from stackemic import Stack

    class InheritedIdStackTable(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = "inherited_id_order_stack"
        name: str
        revision: int

    class InheritedIdPlainTable(BaseModel):
        __tablename__ = "inherited_id_order_plain"
        name: str
        revision: int

    expected = ["name", "revision", "id", "created_at", "updated_at"]
    assert _column_names(InheritedIdStackTable) == expected
    assert _column_names(InheritedIdPlainTable) == expected


def test_late_declared_id_keeps_declared_position_for_plain_and_stack_tables():
    from stackemic import Stack

    class LateIdStackTable(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = "late_id_order_stack"
        name: str
        id: int

    class LateIdPlainTable(BaseModel):
        __tablename__ = "late_id_order_plain"
        name: str
        id: int

    expected = ["name", "id", "created_at", "updated_at"]
    assert _column_names(LateIdStackTable) == expected
    assert _column_names(LateIdPlainTable) == expected


def test_non_id_primary_key_column_order_matches_for_plain_and_stack_tables():
    from stackemic import Stack

    class NamedKeyStackTable(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = "named_key_order_stack"
        name: Mapped[str] = mapped_column(String(64), primary_key=True)
        title: Mapped[str] = mapped_column(String(255), nullable=False)

    class NamedKeyPlainTable(BaseModel):
        __tablename__ = "named_key_order_plain"
        name: Mapped[str] = mapped_column(String(64), primary_key=True)
        title: Mapped[str] = mapped_column(String(255), nullable=False)

    expected = ["name", "title", "created_at", "updated_at"]
    assert _column_names(NamedKeyStackTable) == expected
    assert _column_names(NamedKeyPlainTable) == expected


def test_declared_timestamp_override_keeps_declared_position():
    class OverriddenTimestampTable(BaseModel):
        __tablename__ = "overridden_timestamp_order"
        name: str
        created_at: datetime = Column(DateTime, nullable=True)
        title: str

    assert _column_names(OverriddenTimestampTable) == [
        "name",
        "created_at",
        "title",
        "id",
        "updated_at",
    ]
    assert OverriddenTimestampTable.__table__.c.created_at.nullable is True


def test_reusable_base_fields_precede_concrete_fields_and_inherited_identity():
    class OrderedReusableDefaults(BaseModel):
        token: str
        payload_json: str = Column(Text, default="{}", nullable=False)

    class ConcreteOrderedReusableDefaults(OrderedReusableDefaults):
        __tablename__ = "concrete_ordered_reusable_defaults"
        name: str

    assert _column_names(ConcreteOrderedReusableDefaults) == [
        "token",
        "payload_json",
        "name",
        "id",
        "created_at",
        "updated_at",
    ]
