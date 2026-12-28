from __future__ import annotations

import pytest
from sqlalchemy import Column, inspect
from sqlalchemy.exc import IntegrityError
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import (
    ForeignKey,
    ForeignKeyConstraint,
    Mapped,
    PrimaryKeyConstraint,
    String,
    mapped_column,
    relationship,
)
from stackemic.tooling.testing.helpers import testing_database_for


class RelationshipParent(BaseModel):
    __tablename__ = "orm_relationship_parents"

    label: Mapped[str] = mapped_column(String(64), nullable=False)
    children: Mapped[list["RelationshipChild"]] = relationship(
        "RelationshipChild",
        back_populates="parent",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class RelationshipChild(BaseModel):
    __tablename__ = "orm_relationship_children"

    parent_id: Mapped[str] = mapped_column(
        ForeignKey("orm_relationship_parents.id", ondelete="CASCADE"),
        nullable=False,
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    parent: Mapped[RelationshipParent] = relationship(
        "RelationshipParent",
        back_populates="children",
    )


class CompositeRelationshipParent(BaseModel):
    __tablename__ = "orm_composite_relationship_parents"

    namespace: Mapped[str] = mapped_column(String(64), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    children: Mapped[list["CompositeRelationshipChild"]] = relationship(
        "CompositeRelationshipChild",
        back_populates="parent",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __constraints__ = [
        PrimaryKeyConstraint(
            "namespace",
            "external_id",
            name="pk_orm_composite_relationship_parents",
        )
    ]


class CompositeRelationshipChild(BaseModel):
    __tablename__ = "orm_composite_relationship_children"

    parent_namespace: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_external_id: Mapped[str] = mapped_column(String(64), nullable=False)
    parent: Mapped[CompositeRelationshipParent] = relationship(
        "CompositeRelationshipParent",
        back_populates="children",
    )

    __constraints__ = [
        ForeignKeyConstraint(
            ["parent_namespace", "parent_external_id"],
            [
                "orm_composite_relationship_parents.namespace",
                "orm_composite_relationship_parents.external_id",
            ],
            name="fk_orm_composite_relationship_children_parent",
            ondelete="CASCADE",
        )
    ]


class UntypedRelationshipParent(BaseModel):
    __tablename__ = "orm_untyped_relationship_parents"

    children = relationship(
        "UntypedRelationshipChild",
        back_populates="parent",
        cascade="all, delete-orphan",
    )


class UntypedRelationshipChild(BaseModel):
    __tablename__ = "orm_untyped_relationship_children"

    parent_id: Mapped[str] = mapped_column(
        ForeignKey("orm_untyped_relationship_parents.id"),
        nullable=False,
    )
    parent = relationship(
        "UntypedRelationshipParent",
        back_populates="children",
    )


class LateRelationshipParent(BaseModel):
    __tablename__ = "orm_late_relationship_parents"


class LateRelationshipChild(BaseModel):
    __tablename__ = "orm_late_relationship_children"

    parent_id: Mapped[str] = mapped_column(
        ForeignKey("orm_late_relationship_parents.id"),
        nullable=False,
    )


LateRelationshipParent.children = relationship(
    "LateRelationshipChild",
    back_populates="parent",
    cascade="all, delete-orphan",
)
LateRelationshipChild.parent = relationship(
    "LateRelationshipParent",
    back_populates="children",
)


class RebuiltRelationshipParent(BaseModel):
    __tablename__ = "orm_rebuilt_relationship_parents"

    children: Mapped[list["RebuiltRelationshipChild"]] = relationship(
        "RebuiltRelationshipChild",
        back_populates="parent",
        cascade="all, delete-orphan",
    )


class RebuiltRelationshipChild(BaseModel):
    __tablename__ = "orm_rebuilt_relationship_children"

    parent_id: Mapped[str] = mapped_column(
        ForeignKey("orm_rebuilt_relationship_parents.id"),
        nullable=False,
    )
    parent: Mapped[RebuiltRelationshipParent] = relationship(
        "RebuiltRelationshipParent",
        back_populates="children",
    )


def _runtime(*models: type[BaseModel]):
    return testing_database_for(models).build()


def test_annotated_forward_relationships_are_not_column_fields() -> None:
    assert "children" not in RelationshipParent.__fields__
    assert "children" not in RelationshipParent.__raw_fields__
    assert "parent" not in RelationshipChild.__fields__
    assert "parent" not in RelationshipChild.__raw_fields__
    assert list(inspect(RelationshipParent).relationships.keys()) == ["children"]
    assert list(inspect(RelationshipChild).relationships.keys()) == ["parent"]
    assert RelationshipParent.children.property.back_populates == "parent"
    assert RelationshipChild.parent.property.back_populates == "children"


def test_bidirectional_relationship_persists_and_delete_orphan_removes_child() -> None:
    runtime = _runtime(RelationshipParent, RelationshipChild)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = RelationshipParent(id="parent", label="parent")
            child = RelationshipChild(id="child", label="child")
            parent.children.append(child)
            Session.add(parent)
            Session.commit()

            assert child.parent is parent
            assert child.parent_id == parent.id

            parent.children.remove(child)
            Session.commit()
            assert Session.query(RelationshipChild).count() == 0


def test_passive_delete_uses_database_on_delete_cascade() -> None:
    runtime = _runtime(RelationshipParent, RelationshipChild)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = RelationshipParent(id="cascade-parent", label="parent")
            parent.children.append(RelationshipChild(id="cascade-child", label="child"))
            Session.add(parent)
            Session.commit()

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = Session.get(RelationshipParent, "cascade-parent")
            assert parent is not None
            Session.delete(parent)
            Session.commit()
            assert Session.query(RelationshipChild).count() == 0


def test_composite_foreign_key_relationship_round_trips_and_rejects_orphans() -> None:
    runtime = _runtime(CompositeRelationshipParent, CompositeRelationshipChild)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = CompositeRelationshipParent(
                namespace="tenant",
                external_id="parent",
            )
            child = CompositeRelationshipChild(id="child")
            parent.children.append(child)
            Session.add(parent)
            Session.commit()

            assert child.parent is parent
            assert child.parent_namespace == "tenant"
            assert child.parent_external_id == "parent"

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            Session.add(
                CompositeRelationshipChild(
                    id="orphan",
                    parent_namespace="tenant",
                    parent_external_id="missing",
                )
            )
            with pytest.raises(IntegrityError):
                Session.flush()


def test_untyped_relationship_declarations_are_imperatively_mapped() -> None:
    assert list(inspect(UntypedRelationshipParent).relationships.keys()) == ["children"]
    assert list(inspect(UntypedRelationshipChild).relationships.keys()) == ["parent"]


def test_late_assigned_relationships_are_mapped_during_app_registration() -> None:
    Stackemic(
        "late-relationship-registration",
        stacks=[Stack(LateRelationshipParent), Stack(LateRelationshipChild)],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )

    assert list(inspect(LateRelationshipParent).relationships.keys()) == ["children"]
    assert list(inspect(LateRelationshipChild).relationships.keys()) == ["parent"]


def test_relationships_survive_mapper_rebuilds() -> None:
    RebuiltRelationshipParent.__annotations__["plugin_label"] = str
    RebuiltRelationshipParent.plugin_label = Column(
        "plugin_label",
        String(64),
        nullable=True,
    )

    RebuiltRelationshipParent._extract_fields()
    RebuiltRelationshipParent._extract_raw_fields()
    RebuiltRelationshipParent._ensure_orm_mapping(force=True)

    assert "plugin_label" in inspect(RebuiltRelationshipParent).columns
    assert list(inspect(RebuiltRelationshipParent).relationships.keys()) == ["children"]
    assert list(inspect(RebuiltRelationshipChild).relationships.keys()) == ["parent"]
