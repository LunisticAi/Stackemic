from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from stackemic import BaseModel, Session
from stackemic.schema import Column, ForeignKeyConstraint, PrimaryKeyConstraint, String
from stackemic.tooling.testing.helpers import testing_database_for


class OrmForeignKeyParent(BaseModel):
    __tablename__ = "orm_foreign_key_parents"

    label: str = Column(String(64), nullable=False)


class OrmForeignKeyChild(BaseModel):
    __tablename__ = "orm_foreign_key_children"

    parent_id: str = Column(String(36), nullable=False)
    label: str = Column(String(64), nullable=False)

    __constraints__ = [
        ForeignKeyConstraint(
            ["parent_id"],
            ["orm_foreign_key_parents.id"],
            name="fk_orm_foreign_key_children_parent",
            ondelete="CASCADE",
        )
    ]


class OrmCompositeForeignKeyParent(BaseModel):
    __tablename__ = "orm_composite_foreign_key_parents"

    namespace: str = Column(String(64), primary_key=True)
    external_id: str = Column(String(64), primary_key=True)

    __constraints__ = [
        PrimaryKeyConstraint(
            "namespace",
            "external_id",
            name="pk_orm_composite_foreign_key_parents",
        )
    ]


class OrmCompositeForeignKeyChild(BaseModel):
    __tablename__ = "orm_composite_foreign_key_children"

    parent_namespace: str = Column(String(64), nullable=False)
    parent_external_id: str = Column(String(64), nullable=False)

    __constraints__ = [
        ForeignKeyConstraint(
            ["parent_namespace", "parent_external_id"],
            [
                "orm_composite_foreign_key_parents.namespace",
                "orm_composite_foreign_key_parents.external_id",
            ],
            name="fk_orm_composite_foreign_key_children_parent",
        )
    ]


def _runtime(*models: type[BaseModel]):
    return testing_database_for(models).build()


def test_cross_model_foreign_keys_share_resolvable_mapper_metadata() -> None:
    assert OrmForeignKeyParent.__mapper__.registry is not OrmForeignKeyChild.__mapper__.registry
    assert OrmForeignKeyParent.__table__.metadata is OrmForeignKeyChild.__table__.metadata
    assert (
        OrmCompositeForeignKeyParent.__table__.metadata
        is OrmCompositeForeignKeyChild.__table__.metadata
    )


def test_session_flush_persists_child_for_declarative_foreign_key() -> None:
    runtime = _runtime(OrmForeignKeyChild, OrmForeignKeyParent)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = OrmForeignKeyParent(id="parent", label="parent")
            Session.add(OrmForeignKeyChild(id="child", parent_id="parent", label="child"))
            Session.add(parent)
            Session.flush([parent])
            Session.flush()
            Session.commit()

    with runtime.session_local() as database_session:
        assert database_session.query(OrmForeignKeyChild).count() == 1


def test_session_flush_reports_database_integrity_for_orphan_foreign_key() -> None:
    runtime = _runtime(OrmForeignKeyChild, OrmForeignKeyParent)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            Session.add(OrmForeignKeyChild(id="orphan", parent_id="missing", label="child"))
            with pytest.raises(IntegrityError):
                Session.flush()


def test_parent_delete_cascades_for_rows_inserted_through_session() -> None:
    runtime = _runtime(OrmForeignKeyChild, OrmForeignKeyParent)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = OrmForeignKeyParent(id="parent", label="parent")
            Session.add(parent)
            Session.flush([parent])
            Session.add(OrmForeignKeyChild(id="child", parent_id="parent", label="child"))
            Session.commit()
            Session.delete(parent)
            Session.commit()

    with runtime.session_local() as database_session:
        assert database_session.query(OrmForeignKeyChild).count() == 0


def test_composite_foreign_key_supports_session_flush_and_rejects_orphans() -> None:
    runtime = _runtime(OrmCompositeForeignKeyChild, OrmCompositeForeignKeyParent)

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            parent = OrmCompositeForeignKeyParent(
                namespace="tenant",
                external_id="parent",
            )
            Session.add(parent)
            Session.flush([parent])
            Session.add(
                OrmCompositeForeignKeyChild(
                    id="child",
                    parent_namespace="tenant",
                    parent_external_id="parent",
                )
            )
            Session.flush()
            Session.commit()

    with runtime.session_local() as database_session:
        with Session.use(database_session):
            Session.add(
                OrmCompositeForeignKeyChild(
                    id="orphan",
                    parent_namespace="tenant",
                    parent_external_id="missing",
                )
            )
            with pytest.raises(IntegrityError):
                Session.flush()
