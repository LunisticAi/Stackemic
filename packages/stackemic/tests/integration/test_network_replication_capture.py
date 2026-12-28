"""Capture of local writes to replicated tables, in the same transaction."""

from __future__ import annotations

import json
from typing import Optional

import pytest
from sqlalchemy import delete, event, func, insert, select, text, update
from stackemic import BaseModel, Stack
from stackemic.mesh import (
    LocalNetwork,
    MembershipError,
    NotOwnerError,
    ReplicationWriteForbidden,
)
from stackemic.mesh.schema import (
    BLOB_HOLDERS_TABLE,
    CHANGES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
    NETWORK_STATE_TABLE,
    REPLICA_COLUMNS_TABLE,
    REPLICA_ROWS_TABLE,
)
from stackemic.runtime.network import membership
from stackemic.runtime.network.replication import capture

from .network_support import build_app, fast_network, make_admin, new_network_seed

OTHER_NODE = "f" * 64


class CaptureNote(BaseModel):
    __tablename__ = "capture_notes"

    title: str = ""
    body: str = ""


class CaptureShared(BaseModel):
    __tablename__ = "capture_shared"

    title: str = ""
    body: str = ""


class CaptureTenanted(BaseModel):
    __tablename__ = "capture_tenanted"
    __tenant_key__ = "tenant_id"

    tenant_id: Optional[str] = None
    title: str = ""


class CaptureLocal(BaseModel):
    __tablename__ = "capture_local"

    title: str = ""


def note(**values):
    return CaptureNote(**{"title": "", "body": "", **values})


def shared(**values):
    return CaptureShared(**{"title": "", "body": "", **values})


def tenanted(**values):
    return CaptureTenanted(**{"title": "", "tenant_id": None, **values})


def local(**values):
    return CaptureLocal(**{"title": "", **values})


STACKS = [Stack(CaptureNote), Stack(CaptureShared), Stack(CaptureTenanted), Stack(CaptureLocal)]
REPLICATE = {
    CaptureNote: "owner",
    CaptureShared: "multi_writer",
    CaptureTenanted: "owner",
}


@pytest.fixture
def app(tmp_path):
    value = build_app(
        tmp_path,
        "capture",
        fast_network(LocalNetwork(), roles=("admin",), scopes=REPLICATE),
        stacks=STACKS,
    )
    yield value
    value.database_runtime.engine.dispose()


@pytest.fixture
def live_app(tmp_path):
    value = build_app(
        tmp_path,
        "capture-live",
        fast_network(
            LocalNetwork(),
            roles=("admin",),
            scopes=REPLICATE,
            live=(CaptureShared,),
        ),
        stacks=STACKS,
    )
    yield value
    value.database_runtime.engine.dispose()


def rows(app, table):
    with app.database_runtime.engine.connect() as connection:
        return list(
            connection.execute(select(table).order_by(*table.primary_key.columns)).mappings()
        )


def changes(app):
    return rows(app, CHANGES_TABLE)


def commit(app, *objects) -> None:
    with app.database_runtime.session_local() as session:
        session.add_all(objects)
        session.commit()


def test_insert_update_delete_each_write_one_change(app) -> None:
    node = app.network.node_id
    with app.database_runtime.session_local() as session:
        row = note(title="first", body="keep")
        session.add(row)
        session.commit()
        note_id = row.id
        row.title = "second"
        session.commit()
        session.delete(row)
        session.commit()
    recorded = changes(app)
    assert [(row["origin_node"], row["origin_seq"], row["op"]) for row in recorded] == [
        (node, 1, "insert"),
        (node, 2, "update"),
        (node, 3, "delete"),
    ]
    assert {row["table_name"] for row in recorded} == {"capture_notes"}
    assert {row["primary_key"] for row in recorded} == {note_id}
    insert_columns, update_columns, delete_columns = (
        json.loads(row["columns"]) for row in recorded
    )
    assert insert_columns["title"] == "first"
    assert insert_columns["body"] == "keep"
    assert insert_columns["id"] == note_id
    assert update_columns["title"] == "second"
    assert "body" not in update_columns
    assert "created_at" not in update_columns
    assert delete_columns == {}
    assert (
        recorded[0]["schema_fingerprint"]
        == app.network.replication_plan.get("capture_notes").fingerprint
    )
    assert len({row["hlc"] for row in recorded}) == 3
    assert [row["hlc"] for row in recorded] == sorted(row["hlc"] for row in recorded)
    state = rows(app, NETWORK_STATE_TABLE)
    assert [(row["node_id"], row["next_seq"]) for row in state] == [(node, 4)]
    assert state[0]["hlc"] == recorded[-1]["hlc"]
    replica = rows(app, REPLICA_ROWS_TABLE)
    assert [(row["table_name"], row["owner_node"], row["deleted"]) for row in replica] == [
        ("capture_notes", node, True)
    ]
    assert replica[0]["hlc"] == recorded[-1]["hlc"]
    assert rows(app, REPLICA_COLUMNS_TABLE) == []


def _signed_wire(row) -> dict:
    wire = {key: value for key, value in row.items() if key not in ("received_at", "log_position")}
    wire["columns"] = json.loads(row["columns"])
    return wire


def test_every_change_carries_the_signature_of_the_node(app) -> None:
    from stackemic.runtime.network.replication.signing import verify_change

    with app.database_runtime.session_local() as session:
        row = note(id="a", title="a")
        session.add(row)
        session.commit()
        row.title = "b"
        session.commit()
        session.delete(row)
        session.commit()
    stored = changes(app)
    assert [row["op"] for row in stored] == ["insert", "update", "delete"]
    assert len({row["signature"] for row in stored}) == 3
    for row in stored:
        assert row["origin_node"] == app.network.node_id
        assert verify_change(_signed_wire(row)) is True
    tampered = {**_signed_wire(stored[0]), "primary_key": "z"}
    assert verify_change(tampered) is False
    # The signature covers the column values: a changed value does not verify.
    changed = _signed_wire(stored[0])
    changed["columns"] = {**changed["columns"], "title": "other"}
    assert verify_change(changed) is False


def test_update_keeps_the_life_clock_of_the_row(app) -> None:
    with app.database_runtime.session_local() as session:
        row = shared(id="s", title="a", body="b")
        session.add(row)
        session.commit()
        row.title = "c"
        session.commit()
    recorded = changes(app)
    replica = rows(app, REPLICA_ROWS_TABLE)
    assert replica[0]["hlc"] == recorded[0]["hlc"]
    assert recorded[1]["hlc"] > recorded[0]["hlc"]
    assert replica[0]["deleted"] is False


def test_update_of_an_untracked_row_starts_with_the_minimum_clock(app) -> None:
    with capture.applying(), app.database_runtime.engine.begin() as connection:
        connection.execute(
            insert(CaptureShared.__table__).values(
                id="old", title="a", body="b", created_at=_now(), updated_at=_now()
            )
        )
    with app.database_runtime.session_local() as session:
        session.get(CaptureShared, "old").title = "new"
        session.commit()
    (replica,) = rows(app, REPLICA_ROWS_TABLE)
    assert replica["hlc"] == "0000000000000-000000-" + app.network.node_id


def test_rollback_leaves_no_change_and_no_row(app) -> None:
    with app.database_runtime.session_local() as session:
        session.add(note(title="gone"))
        session.flush()
        session.rollback()
    assert changes(app) == []
    assert rows(app, REPLICA_ROWS_TABLE) == []
    assert [row["next_seq"] for row in rows(app, NETWORK_STATE_TABLE)] == [1]


def test_flush_failure_does_not_leave_capture_open(app) -> None:
    with app.database_runtime.session_local() as session:
        session.add(note(id="same", title="a"))
        session.commit()
        session.add(note(id="same", title="b"))
        with pytest.raises(Exception):  # noqa: B017 - duplicate primary key
            session.flush()
        session.rollback()
    with pytest.raises(ReplicationWriteForbidden):
        with app.database_runtime.engine.begin() as connection:
            connection.execute(insert(CaptureNote.__table__).values(id="x", title="x"))


def _foreign_note(app) -> None:
    """A row ``foreign`` of ``capture_notes`` that another node owns."""

    with capture.applying(), app.database_runtime.engine.begin() as connection:
        connection.execute(
            insert(CaptureNote.__table__).values(
                id="foreign", title="theirs", body="", created_at=_now(), updated_at=_now()
            )
        )
        connection.execute(
            insert(REPLICA_ROWS_TABLE).values(
                table_name="capture_notes",
                primary_key="foreign",
                owner_node=OTHER_NODE,
                hlc="0000000000001-000000-" + OTHER_NODE,
                deleted=False,
            )
        )


def test_non_owner_cannot_update_or_delete_before_any_sql(app) -> None:
    _foreign_note(app)
    with app.database_runtime.session_local() as session:
        note = session.get(CaptureNote, "foreign")
        note.title = "mine now"
        with pytest.raises(NotOwnerError):
            session.flush()
        session.rollback()
        note = session.get(CaptureNote, "foreign")
        session.delete(note)
        with pytest.raises(NotOwnerError):
            session.flush()
        session.rollback()
    assert changes(app) == []
    with app.database_runtime.engine.connect() as connection:
        title = connection.execute(
            select(CaptureNote.__table__.c.title).where(CaptureNote.__table__.c.id == "foreign")
        ).scalar_one()
    assert title == "theirs"


def test_a_refused_flush_leaves_the_sql_guards_on(app) -> None:
    """A flush that ``NotOwnerError`` stops runs no SQL, so it must not open the SQL guards."""

    _foreign_note(app)
    with app.database_runtime.session_local() as session:
        row = session.get(CaptureNote, "foreign")
        row.title = "mine now"
        with pytest.raises(NotOwnerError):
            session.flush()
        with pytest.raises(ReplicationWriteForbidden):
            session.connection().exec_driver_sql("DELETE FROM capture_notes")
        with app.database_runtime.engine.begin() as connection:
            with pytest.raises(ReplicationWriteForbidden):
                connection.execute(delete(CaptureNote.__table__))
        session.rollback()
    assert [row["id"] for row in rows(app, CaptureNote.__table__)] == ["foreign"]


def test_a_change_too_large_for_one_pull_answer_is_refused(tmp_path) -> None:
    """A change that no pull answer can carry would stop every peer at it, so it is never written."""

    small = build_app(
        tmp_path,
        "small",
        fast_network(LocalNetwork(), roles=("admin",), scopes=REPLICATE, max_message_bytes=65_536),
        stacks=STACKS,
    )
    try:
        commit(small, note(id="fits", body="x" * 40_000))
        with pytest.raises(ReplicationWriteForbidden):
            commit(small, note(id="huge", body="x" * 65_536))
        assert [row["id"] for row in rows(small, CaptureNote.__table__)] == ["fits"]
        assert [change["primary_key"] for change in changes(small)] == ["fits"]
    finally:
        small.database_runtime.engine.dispose()


def test_a_local_insert_over_a_row_deleted_by_another_owner_takes_the_row(app) -> None:
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            insert(REPLICA_ROWS_TABLE).values(
                table_name="capture_notes",
                primary_key="reused",
                owner_node=OTHER_NODE,
                hlc="0000000000001-000000-" + OTHER_NODE,
                deleted=True,
            )
        )
    with app.database_runtime.session_local() as session:
        row = note(id="reused", title="mine")
        session.add(row)
        session.commit()
        row.title = "mine, edited"
        session.commit()
    (replica,) = [row for row in rows(app, REPLICA_ROWS_TABLE) if row["primary_key"] == "reused"]
    assert (replica["owner_node"], replica["deleted"]) == (app.network.node_id, False)
    assert [change["op"] for change in changes(app)] == ["insert", "update"]


def _now():
    from datetime import datetime

    return datetime.now()


def test_unsupported_writes_to_a_replicated_table_are_forbidden(app) -> None:
    table = CaptureNote.__table__
    commit(app, note(id="a", title="a"))
    with app.database_runtime.session_local() as session:
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(update(CaptureNote).where(CaptureNote.id == "a").values(title="b"))
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(delete(CaptureNote).where(CaptureNote.id == "a"))
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(insert(table).values(id="b", title="b"))
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(text("UPDATE capture_notes SET title = 'x'"))
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(text("delete from CAPTURE_NOTES"))
        session.rollback()
    assert len(changes(app)) == 1


def test_driver_level_sql_writes_to_a_replicated_table_are_forbidden(app) -> None:
    commit(app, note(id="a", title="a"))
    with app.database_runtime.session_local() as session:
        connection = session.connection()
        with pytest.raises(ReplicationWriteForbidden):
            connection.exec_driver_sql("DELETE FROM capture_notes")
        session.rollback()
        connection = session.connection()
        with pytest.raises(ReplicationWriteForbidden):
            connection.exec_driver_sql(
                "INSERT INTO capture_notes (id, title) VALUES (?, ?)", [("b", "b"), ("c", "c")]
            )
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(
                text("DELETE FROM capture_notes RETURNING id").columns(id=CaptureNote.id.type)
            )
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(insert(CaptureNote.__table__), [{"id": "d"}, {"id": "e"}])
        session.rollback()
        with pytest.raises(ReplicationWriteForbidden):
            session.execute(insert(CaptureNote), [{"id": "f"}, {"id": "g"}])
        session.rollback()
        assert (
            session.connection().exec_driver_sql("SELECT count(*) FROM capture_notes").scalar() == 1
        )
    with app.database_runtime.engine.begin() as connection:
        with pytest.raises(ReplicationWriteForbidden):
            connection.exec_driver_sql("UPDATE capture_notes SET title = 'x'")
        for sql in (
            'DELETE /* hide */ FROM "main"."capture_notes"',
            "WITH gone AS (SELECT 1) UPDATE OR REPLACE `capture_notes` SET title = 'x'",
            "REPLACE INTO [capture_notes] (id) VALUES ('z')",
            "DELETE FROM capture_notes -- trailing",
        ):
            with pytest.raises(ReplicationWriteForbidden):
                connection.exec_driver_sql(sql)
        connection.exec_driver_sql("SELECT title FROM capture_notes")
        connection.exec_driver_sql("DELETE FROM capture_local")
    assert len(changes(app)) == 1


def test_reads_and_applying_blocks_are_allowed(app) -> None:
    commit(app, note(id="a", title="a"))
    with app.database_runtime.session_local() as session:
        assert session.execute(text("SELECT count(*) FROM capture_notes")).scalar_one() == 1
        assert (
            session.execute(select(func.count()).select_from(CaptureNote.__table__)).scalar_one()
            == 1
        )
    with capture.applying(), app.database_runtime.engine.begin() as connection:
        connection.execute(update(CaptureNote.__table__).values(title="applied"))
    assert len(changes(app)) == 1


def test_writes_to_other_tables_are_untouched(app) -> None:
    commit(app, local(id="l", title="a"))
    with app.database_runtime.session_local() as session:
        session.execute(update(CaptureLocal).where(CaptureLocal.id == "l").values(title="b"))
        session.execute(text("UPDATE capture_local SET title = 'c'"))
        session.commit()
    assert changes(app) == []
    assert rows(app, REPLICA_ROWS_TABLE) == []


def test_tenant_is_captured(app) -> None:
    commit(app, tenanted(id="t", tenant_id="tenant-a", title="x"), note(id="n"))
    by_table = {row["table_name"]: row for row in changes(app)}
    assert by_table["capture_tenanted"]["tenant"] == "tenant-a"
    assert by_table["capture_notes"]["tenant"] is None


def test_multi_writer_records_one_clock_per_written_column(app) -> None:
    with app.database_runtime.session_local() as session:
        row = shared(id="s", title="a", body="b")
        session.add(row)
        session.commit()
        row.title = "c"
        session.commit()
    recorded = changes(app)
    columns = {
        row["column_name"]: row["hlc"]
        for row in rows(app, REPLICA_COLUMNS_TABLE)
        if row["primary_key"] == "s"
    }
    assert set(columns) >= {"id", "title", "body"}
    assert columns["title"] == recorded[1]["hlc"]
    assert columns["body"] == recorded[0]["hlc"]


def test_owner_rows_record_one_clock_per_written_column_and_drop_them_at_delete(app) -> None:
    with app.database_runtime.session_local() as session:
        row = note(id="o", title="a", body="b")
        session.add(row)
        session.commit()
        row.title = "c"
        session.commit()
        recorded = changes(app)
        columns = {
            item["column_name"]: item["hlc"]
            for item in rows(app, REPLICA_COLUMNS_TABLE)
            if item["primary_key"] == "o"
        }
        assert columns["title"] == recorded[1]["hlc"]
        assert columns["body"] == recorded[0]["hlc"]
        session.delete(row)
        session.commit()
    assert rows(app, REPLICA_COLUMNS_TABLE) == []


def test_every_change_gets_the_next_log_position(app) -> None:
    commit(app, note(id="a"), note(id="b"))
    with app.database_runtime.session_local() as session:
        item = session.get(CaptureNote, "a")
        item.title = "changed"
        session.commit()
    positions = [row["log_position"] for row in changes(app)]
    assert positions == sorted(positions) and len(set(positions)) == 3


def test_record_local_change_requires_a_replicated_table(app) -> None:
    with app.database_runtime.session_local() as session:
        with pytest.raises(ValueError, match="not replicated"):
            capture.record_local_change(
                session, table_name="capture_local", primary_key="x", op="insert", columns={}
            )


def test_revoke_writes_one_revocation_and_one_change(app) -> None:
    seed = new_network_seed()
    with pytest.raises(MembershipError):
        membership.revoke(app, OTHER_NODE, "nope", force=True)
    make_admin(app, seed)
    membership.revoke(app, OTHER_NODE, "compromised", force=True)
    revocations = rows(app, NETWORK_REVOCATIONS_TABLE)
    assert [(row["node_id"], row["reason"]) for row in revocations] == [(OTHER_NODE, "compromised")]
    recorded = changes(app)
    assert len(recorded) == 1
    assert recorded[0]["table_name"] == "_stackemic_network_revocations"
    assert recorded[0]["primary_key"] == revocations[0]["id"]
    assert recorded[0]["op"] == "insert"
    assert recorded[0]["tenant"] is None
    from stackemic.runtime.network.replication.signing import verify_change

    assert verify_change(_signed_wire(recorded[0])) is True
    columns = json.loads(recorded[0]["columns"])
    assert columns["node_id"] == OTHER_NODE
    assert columns["reason"] == "compromised"
    replica = rows(app, REPLICA_ROWS_TABLE)
    assert [(row["table_name"], row["owner_node"]) for row in replica] == [
        ("_stackemic_network_revocations", app.network.node_id)
    ]


def _holder_values(row_id: str, sha256: str = "a" * 64) -> dict:
    return {"id": row_id, "node_id": OTHER_NODE, "sha256": sha256, "tenant": "t1", "size": 3}


def test_a_framework_row_change_carries_its_tenant(app) -> None:
    with app.database_runtime.session_local() as session:
        capture.write_framework_row(
            session, BLOB_HOLDERS_TABLE.name, _holder_values("h1"), tenant="t1"
        )
        capture.write_framework_row(
            session, BLOB_HOLDERS_TABLE.name, _holder_values("h2", "b" * 64)
        )
        session.commit()
    by_key = {row["primary_key"]: row for row in changes(app)}
    assert by_key["h1"]["tenant"] == "t1"
    assert by_key["h2"]["tenant"] is None


def test_delete_framework_row_records_a_delete(app) -> None:
    with app.database_runtime.session_local() as session:
        capture.write_framework_row(
            session, BLOB_HOLDERS_TABLE.name, _holder_values("h1"), tenant="t1"
        )
        capture.delete_framework_row(session, BLOB_HOLDERS_TABLE.name, "h1", tenant="t1")
        session.commit()
    assert rows(app, BLOB_HOLDERS_TABLE) == []
    recorded = changes(app)
    assert [(row["op"], row["primary_key"], row["tenant"]) for row in recorded] == [
        ("insert", "h1", "t1"),
        ("delete", "h1", "t1"),
    ]
    assert json.loads(recorded[1]["columns"]) == {}
    with app.database_runtime.session_local() as session:
        with pytest.raises(ValueError, match="not a replicated framework table"):
            capture.delete_framework_row(session, "capture_notes", "x")


def test_changes_of_one_transaction_share_its_first_sequence(app) -> None:
    commit(app, note(title="a"), note(title="b"), note(title="c"))
    commit(app, note(title="d"))
    recorded = changes(app)
    assert [row["txn_seq"] for row in recorded] == [1, 1, 1, 4]
    assert [row["origin_seq"] for row in recorded] == [1, 2, 3, 4]


def test_a_transaction_with_a_live_change_is_live_as_a_whole(live_app) -> None:
    commit(live_app, note(title="bulk"), shared(title="live"), note(title="bulk too"))
    commit(live_app, note(title="only bulk"))
    recorded = changes(live_app)
    assert [row["lane"] for row in recorded] == ["live", "live", "live", "bulk"]


def test_moving_a_transaction_to_the_live_lane_reads_only_its_own_positions(live_app) -> None:
    # The update must use the (origin_node, origin_seq) index: a transaction starts at its first
    # sequence, so the rows to move are at or after it.
    statements: list[str] = []
    engine = live_app.database_runtime.engine

    def record(connection, cursor, statement, parameters, context, executemany) -> None:
        if statement.lstrip().upper().startswith("UPDATE _STACKEMIC_CHANGES"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        commit(live_app, note(title="bulk"), shared(title="live"))
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(statements) == 1
    assert "origin_seq >=" in statements[0]


def _count_commits(app) -> list[int]:
    calls: list[int] = []
    engine = app.database_runtime.engine
    capture._CAPTURES[engine]._on_commit = lambda: calls.append(1)
    return calls


def test_a_commit_with_changes_calls_on_commit_once(app) -> None:
    calls = _count_commits(app)
    commit(app, note(title="a"), note(title="b"))
    assert calls == [1]


def test_a_commit_without_changes_does_not_call_on_commit(app) -> None:
    calls = _count_commits(app)
    commit(app, local(title="not replicated"))
    with app.database_runtime.session_local() as session:
        session.execute(select(func.count()).select_from(CHANGES_TABLE))
        session.commit()
    assert calls == []


def test_a_rolled_back_transaction_does_not_call_on_commit(app) -> None:
    calls = _count_commits(app)
    with app.database_runtime.session_local() as session:
        session.add(note(title="gone"))
        session.flush()
        session.rollback()
    assert calls == []
    assert changes(app) == []
    commit(app, note(title="kept"))
    assert calls == [1]
