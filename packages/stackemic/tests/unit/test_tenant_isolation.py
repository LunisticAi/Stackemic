from __future__ import annotations

from typing import Optional

import pytest
from sqlalchemy import create_engine, exists, func, select, text
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.orm import sessionmaker
from stackemic import BaseModel, Session, tenant_scope
from stackemic.core.identity.tenancy import (
    current_tenant,
    normalize_tenant,
    qualify_tenant_identity,
    unqualify_tenant_identity,
)


class TenantRecord(BaseModel):
    __tablename__ = "tenant_isolation_records"
    __tenant_key__ = "tenant_id"

    id: int
    tenant_id: Optional[str] = None
    name: str


@pytest.fixture
def tenant_db():
    engine = create_engine("sqlite://")
    TenantRecord.__table__.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    with SessionLocal() as db:
        db.add_all(
            [
                TenantRecord(id=1, tenant_id="tenant-a", name="a"),
                TenantRecord(id=2, tenant_id="tenant-b", name="b"),
            ]
        )
        db.commit()
        yield db


def test_tenant_context_is_request_scoped() -> None:
    assert current_tenant() is None


def test_tenant_vector_identity_is_collision_safe_and_reversible() -> None:
    first = qualify_tenant_identity("tenant", "item\x1fother")
    second = qualify_tenant_identity("tenant\x1fitem", "other")

    assert first != second
    assert unqualify_tenant_identity("tenant", first) == "item\x1fother"
    assert unqualify_tenant_identity("tenant\x1fitem", second) == "other"
    assert unqualify_tenant_identity("another-tenant", first) == first
    with tenant_scope("tenant-a"):
        assert current_tenant() == "tenant-a"
        with tenant_scope("tenant-b"):
            assert current_tenant() == "tenant-b"
        assert current_tenant() == "tenant-a"
    assert current_tenant() is None


def test_tenant_session_scopes_get_list_create_update_delete(tenant_db) -> None:
    foreign = tenant_db.get(TenantRecord, 2)

    with tenant_scope("tenant-a"), Session.use(tenant_db):
        assert [row.id for row in Session.query(TenantRecord).all()] == [1]
        assert Session.get(TenantRecord, 1).name == "a"
        assert Session.get(TenantRecord, 2) is None
        assert (
            Session.get(
                TenantRecord,
                {"id": 1},
                populate_existing=True,
            ).name
            == "a"
        )
        assert Session.get(TenantRecord, {"id": 2}) is None

        created = TenantRecord(id=3, name="created")
        Session.add(created)
        assert created.tenant_id == "tenant-a"

        own = Session.get(TenantRecord, 1)
        own.name = "updated"
        Session.add(own)

        with pytest.raises(PermissionError, match="tenant"):
            Session.add(foreign)
        with pytest.raises(PermissionError, match="tenant"):
            Session.delete(foreign)

        Session.delete(own)
        Session.commit()

    with tenant_scope("tenant-a"):
        assert tenant_db.get(TenantRecord, 1) is None
        assert tenant_db.get(TenantRecord, 3).tenant_id == "tenant-a"
    with tenant_scope("tenant-b"):
        assert tenant_db.get(TenantRecord, 2).name == "b"


def test_tenant_session_rejects_bulk_override_and_missing_context(tenant_db) -> None:
    with tenant_scope("tenant-a"), Session.use(tenant_db):
        with pytest.raises(PermissionError, match="tenant"):
            Session.add_all(
                [
                    TenantRecord(id=4, name="allowed"),
                    TenantRecord(id=5, tenant_id="tenant-b", name="forbidden"),
                ]
            )

    with Session.use(tenant_db), pytest.raises(RuntimeError, match="trusted tenant"):
        Session.query(TenantRecord)


def test_execute_select_without_tenant_fails_closed(tenant_db) -> None:
    with Session.use(tenant_db), pytest.raises(RuntimeError, match="trusted tenant"):
        tenant_db.execute(select(TenantRecord)).all()


def test_tenant_session_rejects_query_for_multiple_tenants(tenant_db) -> None:
    with tenant_scope("tenant-a"), Session.use(tenant_db):
        rows = Session.query(TenantRecord).filter(TenantRecord.tenant_id == "tenant-b").all()

    assert rows == []


def test_bound_sqlalchemy_session_cannot_bypass_tenant_scope(tenant_db) -> None:
    foreign = tenant_db.get(TenantRecord, 2)

    with tenant_scope("tenant-a"), Session.use(tenant_db):
        assert [row.id for row in tenant_db.query(TenantRecord).all()] == [1]
        assert tenant_db.get(TenantRecord, 2) is None
        tenant_db.add(foreign)
        foreign.name = "forbidden"
        with pytest.raises(PermissionError, match="tenant"):
            tenant_db.commit()
        tenant_db.rollback()

    with tenant_scope("tenant-b"):
        assert tenant_db.get(TenantRecord, 2).name == "b"


def test_bound_sqlalchemy_bulk_apis_cannot_bypass_tenant_scope(tenant_db) -> None:
    with tenant_scope("tenant-a"), Session.use(tenant_db):
        with pytest.raises(PermissionError, match="tenant"):
            tenant_db.bulk_insert_mappings(
                TenantRecord,
                [{"id": 10, "tenant_id": "tenant-b", "name": "forbidden"}],
            )
        with pytest.raises(PermissionError, match="tenant"):
            tenant_db.bulk_update_mappings(
                TenantRecord,
                [{"id": 2, "name": "forbidden"}],
            )
        with pytest.raises(PermissionError, match="tenant"):
            tenant_db.bulk_save_objects(
                [TenantRecord(id=11, tenant_id="tenant-b", name="forbidden")]
            )
        mapper = sqlalchemy_inspect(TenantRecord)
        with pytest.raises(PermissionError, match="tenant"):
            tenant_db.bulk_insert_mappings(
                mapper,
                [{"id": 12, "tenant_id": "tenant-b", "name": "forbidden"}],
            )
        with pytest.raises(PermissionError, match="tenant"):
            tenant_db.bulk_update_mappings(
                mapper,
                [{"id": 2, "name": "forbidden"}],
            )

    with tenant_scope("tenant-b"):
        assert tenant_db.get(TenantRecord, 2).name == "b"
        assert tenant_db.get(TenantRecord, 10) is None
        assert tenant_db.get(TenantRecord, 11) is None
        assert tenant_db.get(TenantRecord, 12) is None


def test_bound_sqlalchemy_rejects_untyped_raw_sql_in_tenant_scope(tenant_db) -> None:
    with tenant_scope("tenant-a"), Session.use(tenant_db):
        with pytest.raises(PermissionError, match="raw SQL"):
            Session.execute(text("SELECT * FROM tenant_isolation_records"))
        with pytest.raises(PermissionError, match="connection"):
            Session.connection()
        with pytest.raises(PermissionError, match="tenant"):
            Session.query(TenantRecord).filter(TenantRecord.id == 1).update(
                {TenantRecord.tenant_id: "tenant-b"}
            )


@pytest.mark.asyncio
async def test_async_sqlalchemy_connection_cannot_bypass_tenant_scope(tenant_db) -> None:
    class AsyncSessionFacade:
        def __init__(self) -> None:
            self.sync_session = tenant_db

        async def connection(self):
            return object()

    async_session = AsyncSessionFacade()
    with tenant_scope("tenant-a"), Session.use(async_session):
        with pytest.raises(PermissionError, match="connection"):
            await async_session.connection()


class TenantNote(BaseModel):
    __tablename__ = "tenant_isolation_notes"
    __tenant_key__ = "tenant_id"

    id: int
    tenant_id: Optional[str] = None
    record_id: int
    body: str


@pytest.fixture
def tenant_note_db():
    engine = create_engine("sqlite://")
    TenantRecord.__table__.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    with SessionLocal() as db:
        db.add_all(
            [
                TenantRecord(id=1, tenant_id="tenant-a", name="a"),
                TenantRecord(id=2, tenant_id="tenant-b", name="b"),
                TenantNote(id=10, tenant_id="tenant-a", record_id=1, body="own"),
                TenantNote(id=20, tenant_id="tenant-b", record_id=2, body="b-own"),
                TenantNote(id=30, tenant_id="tenant-b", record_id=1, body="foreign"),
            ]
        )
        db.commit()
        yield db


def test_a_join_to_a_tenant_model_is_filtered(tenant_note_db) -> None:
    with tenant_scope("tenant-a"), Session.use(tenant_note_db):
        rows = (
            Session.query(TenantRecord.id)
            .join(TenantNote, TenantNote.record_id == TenantRecord.id)
            .all()
        )

    assert rows == [(1,)]


def test_an_exists_subquery_on_a_tenant_model_is_filtered(tenant_note_db) -> None:
    foreign_note = select(TenantNote.id).where(
        TenantNote.record_id == TenantRecord.id,
        TenantNote.body == "foreign",
    )

    with tenant_scope("tenant-a"), Session.use(tenant_note_db):
        rows = Session.query(TenantRecord.id).filter(foreign_note.exists()).all()

    assert rows == []


def test_a_core_exists_subquery_on_a_tenant_model_is_refused(tenant_note_db) -> None:
    with tenant_scope("tenant-a"), Session.use(tenant_note_db):
        with pytest.raises(PermissionError, match="ORM entity"):
            Session.query(TenantRecord.id).filter(
                exists().where(
                    TenantNote.record_id == TenantRecord.id,
                    TenantNote.body == "foreign",
                )
            ).all()


def test_a_scalar_subquery_on_a_tenant_model_is_filtered(tenant_note_db) -> None:
    note_count = (
        select(func.count(TenantNote.id))
        .where(TenantNote.record_id == TenantRecord.id)
        .scalar_subquery()
    )

    with tenant_scope("tenant-a"), Session.use(tenant_note_db):
        rows = Session.query(TenantRecord.id, note_count).all()

    assert rows == [(1, 1)]


def test_one_statement_object_reads_each_tenant_its_own_rows(tenant_note_db) -> None:
    statement = select(TenantRecord.id, TenantRecord.name)
    with Session.use(tenant_note_db):
        with tenant_scope("tenant-a"):
            first = tenant_note_db.execute(statement).all()
        with tenant_scope("tenant-b"):
            second = tenant_note_db.execute(statement).all()

    assert first == [(1, "a")]
    assert second == [(2, "b")]


def test_two_tenant_classes_with_one_name_are_both_filtered() -> None:
    def define_model(table_name: str) -> type:
        class SameNameRecord(BaseModel):
            __tablename__ = table_name
            __tenant_key__ = "tenant_id"

            id: int
            tenant_id: Optional[str] = None
            name: str

        return SameNameRecord

    first_model = define_model("same_name_records_first")
    second_model = define_model("same_name_records_second")
    engine = create_engine("sqlite://")
    first_model.__table__.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    with SessionLocal() as db:
        db.add_all(
            [
                first_model(id=1, tenant_id="tenant-a", name="a"),
                first_model(id=2, tenant_id="tenant-b", name="b"),
                second_model(id=1, tenant_id="tenant-a", name="a"),
                second_model(id=2, tenant_id="tenant-b", name="b"),
            ]
        )
        db.commit()
        with tenant_scope("tenant-a"), Session.use(db):
            first_rows = Session.query(first_model).all()
            second_rows = Session.query(second_model).all()

    assert [(row.id, row.tenant_id) for row in first_rows] == [(1, "tenant-a")]
    assert [(row.id, row.tenant_id) for row in second_rows] == [(1, "tenant-a")]


@pytest.mark.parametrize("tenant", ["..", ".", "a/b", "a\\b", "a\x00b", "a\nb", "a\x7fb"])
def test_normalize_tenant_refuses_path_characters(tenant) -> None:
    with pytest.raises(ValueError, match="path separators or control characters"):
        normalize_tenant(tenant)


def test_normalize_tenant_accepts_plain_names() -> None:
    assert normalize_tenant(" tenant-a ") == "tenant-a"
    assert normalize_tenant(42) == "42"


def test_a_framework_statement_runs_in_a_tenant_context_on_a_framework_table(tenant_db) -> None:
    from sqlalchemy import Column, Integer, MetaData, Table, insert
    from stackemic.core.session.proxy import framework_statement

    framework_table = Table("tenant_isolation_framework_rows", MetaData(), Column("id", Integer))
    framework_table.create(tenant_db.get_bind())

    with tenant_scope("tenant-a"), Session.use(tenant_db):
        Session.execute(framework_statement(insert(framework_table).values(id=1)))
        rows = Session.execute(framework_statement(select(framework_table.c.id))).scalars().all()
        with pytest.raises(PermissionError, match="raw SQL"):
            Session.execute(select(framework_table.c.id))

    assert rows == [1]


def test_a_framework_statement_still_cannot_reach_a_tenant_table(tenant_db) -> None:
    from sqlalchemy import update
    from stackemic.core.session.proxy import framework_statement

    table = TenantRecord.__table__
    with tenant_scope("tenant-a"), Session.use(tenant_db):
        with pytest.raises(PermissionError, match="raw SQL"):
            Session.execute(framework_statement(select(table.c.name)))
        with pytest.raises(PermissionError, match="raw SQL"):
            Session.execute(framework_statement(update(table).values(name="x")))
        with pytest.raises(PermissionError, match="raw SQL"):
            Session.execute(framework_statement(text("select name from tenant_isolation_records")))
