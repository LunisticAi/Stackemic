"""Owner rows whose committed state has no change record: capture and the owner audit."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import String, create_engine, delete, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from stackemic import POST, BaseModel, Session, Stack
from stackemic.mesh import LocalNetwork, NotOwnerError
from stackemic.mesh.schema import CHANGES_TABLE, REPLICA_ROWS_TABLE
from stackemic.runtime.network import runtime as runtime_module
from stackemic.runtime.network.replication import capture, sync
from stackemic.runtime.network.replication.audit import record_unlogged_rows
from stackemic.runtime.network.replication.resend import resend_stale_rows

from ._network_helpers import make_app, make_network, new_network_seed, provision, running
from .network_support import wait_until
from .test_network_replication_resend import age_log
from .test_network_replication_sync import Mesh, SyncOwned, add, contents, edit

OTHER_NODE = "f" * 64


class AuditLamp(Stack(BaseModel)):
    __tablename__ = "audit_lamps"

    state: str = "on"

    @POST("finish", auth=False)
    async def finish(self, lamp_id: str) -> dict:
        row = Session.get(AuditLamp, lamp_id)
        row.state = "off"
        await Session.acommit()
        return {"state": row.state}


class _Foreign(DeclarativeBase):
    pass


class ForeignLamp(_Foreign):
    """A second class mapped to the table of ``AuditLamp``, as a reloaded module makes."""

    __tablename__ = "audit_lamps"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    state: Mapped[str] = mapped_column(String)


def lamp_app(tmp_path, name: str = "lamp"):
    app = make_app(
        tmp_path,
        name,
        network=make_network(LocalNetwork(), roles=("admin",), scopes={AuditLamp: "owner"}),
        stacks=[AuditLamp],
    )
    provision(app, new_network_seed())
    return app


@pytest.fixture
def app(tmp_path):
    value = lamp_app(tmp_path)
    yield value
    value.database_runtime.engine.dispose()


@pytest.fixture
async def mesh(tmp_path):
    value = Mesh(tmp_path)
    try:
        yield value
    finally:
        await value.close()


def new_lamp(app, state: str = "on") -> str:
    with app.database_runtime.session_local() as session:
        row = AuditLamp(state=state)
        session.add(row)
        session.commit()
        return str(row.id)


def set_state(app, lamp_id: str, state: str) -> None:
    with app.database_runtime.session_local() as session:
        session.get(AuditLamp, lamp_id).state = state
        session.commit()


def lamp_changes(app, lamp_id: str) -> list[tuple[str, dict]]:
    with app.database_runtime.engine.connect() as connection:
        rows = connection.execute(
            select(CHANGES_TABLE.c.op, CHANGES_TABLE.c.columns)
            .where(
                CHANGES_TABLE.c.table_name == "audit_lamps",
                CHANGES_TABLE.c.primary_key == lamp_id,
            )
            .order_by(CHANGES_TABLE.c.origin_seq)
        ).all()
    return [(op, json.loads(columns)) for op, columns in rows]


def forget_last_change(app, lamp_id: str) -> None:
    """Delete the newest change record of a lamp, as if its write had recorded none."""

    with app.database_runtime.engine.begin() as connection:
        newest = connection.execute(
            select(CHANGES_TABLE.c.log_position)
            .where(
                CHANGES_TABLE.c.table_name == "audit_lamps",
                CHANGES_TABLE.c.primary_key == lamp_id,
            )
            .order_by(CHANGES_TABLE.c.origin_seq.desc())
            .limit(1)
        ).scalar_one()
        connection.execute(delete(CHANGES_TABLE).where(CHANGES_TABLE.c.log_position == newest))


# ---------------------------------------------------------------- capture


def test_a_write_through_another_class_of_a_replicated_table_records_its_change(app) -> None:
    lamp = new_lamp(app)
    with app.database_runtime.session_local() as session:
        session.get(ForeignLamp, lamp).state = "off"
        session.commit()
    assert lamp_changes(app, lamp)[-1] == ("update", {"state": "off"})


def test_another_class_of_an_owner_table_cannot_write_a_row_of_another_owner(app) -> None:
    lamp = new_lamp(app)
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            update(REPLICA_ROWS_TABLE)
            .where(REPLICA_ROWS_TABLE.c.primary_key == lamp)
            .values(owner_node=OTHER_NODE)
        )
    with app.database_runtime.session_local() as session:
        session.get(ForeignLamp, lamp).state = "off"
        with pytest.raises(NotOwnerError):
            session.commit()


async def test_a_stack_call_in_a_start_hook_records_its_change(tmp_path) -> None:
    app = lamp_app(tmp_path)
    lamp = new_lamp(app)
    answers: list[dict] = []

    @app.on_start
    async def finish_at_start(_event) -> None:
        answers.append(await app.astack(AuditLamp).finish(lamp_id=lamp))

    async with running(app):
        assert answers == [{"state": "off"}]
        op, columns = lamp_changes(app, lamp)[-1]
    assert op == "update" and columns["state"] == "off"


def test_a_committed_change_record_is_on_disk_with_its_row(app) -> None:
    lamp = new_lamp(app)
    set_state(app, lamp, "off")
    # Another engine sees only what the commit wrote to the file: no record waits in memory.
    other = create_engine(app.database_runtime.engine.url)
    try:
        with other.connect() as connection:
            ops = (
                connection.execute(
                    select(CHANGES_TABLE.c.op).where(CHANGES_TABLE.c.primary_key == lamp)
                )
                .scalars()
                .all()
            )
    finally:
        other.dispose()
    assert ops == ["insert", "update"]


# ---------------------------------------------------------------- the owner audit


def test_a_node_whose_log_holds_its_rows_records_nothing(app) -> None:
    kept = new_lamp(app)
    set_state(app, kept, "off")
    gone = new_lamp(app)
    with app.database_runtime.session_local() as session:
        session.delete(session.get(AuditLamp, gone))
        session.commit()
    assert record_unlogged_rows(app.network) == 0


def test_an_update_without_a_change_record_is_recorded_once(app) -> None:
    lamp = new_lamp(app)
    set_state(app, lamp, "off")
    forget_last_change(app, lamp)
    assert record_unlogged_rows(app.network) == 1
    op, columns = lamp_changes(app, lamp)[-1]
    assert op == "update" and columns["state"] == "off"
    assert record_unlogged_rows(app.network) == 0


def test_a_write_that_bypassed_capture_is_recorded(app) -> None:
    lamp = new_lamp(app)
    with capture.applying(), app.database_runtime.session_local() as session:
        session.get(AuditLamp, lamp).state = "off"
        session.commit()
    assert lamp_changes(app, lamp) == [("insert", lamp_changes(app, lamp)[0][1])]
    assert record_unlogged_rows(app.network) == 1
    op, columns = lamp_changes(app, lamp)[-1]
    assert op == "update" and columns["state"] == "off"
    assert record_unlogged_rows(app.network) == 0


def test_an_insert_that_bypassed_capture_is_recorded_with_the_whole_row(app) -> None:
    with capture.applying(), app.database_runtime.session_local() as session:
        row = AuditLamp(state="off")
        session.add(row)
        session.commit()
        lamp = str(row.id)
    assert lamp_changes(app, lamp) == []
    assert record_unlogged_rows(app.network) == 1
    [(op, columns)] = lamp_changes(app, lamp)
    assert op == "insert" and columns["state"] == "off" and columns["id"] == lamp
    with app.database_runtime.engine.connect() as connection:
        owner = connection.execute(
            select(REPLICA_ROWS_TABLE.c.owner_node).where(REPLICA_ROWS_TABLE.c.primary_key == lamp)
        ).scalar_one()
    assert owner == app.network.node_id
    assert record_unlogged_rows(app.network) == 0


def test_a_delete_that_bypassed_capture_is_recorded(app) -> None:
    lamp = new_lamp(app)
    with capture.applying(), app.database_runtime.session_local() as session:
        session.delete(session.get(AuditLamp, lamp))
        session.commit()
    assert record_unlogged_rows(app.network) == 1
    assert lamp_changes(app, lamp)[-1] == ("delete", {})
    assert record_unlogged_rows(app.network) == 0


def test_the_audit_leaves_the_rows_of_other_owners_alone(app) -> None:
    lamp = new_lamp(app)
    with app.database_runtime.engine.begin() as connection:
        connection.execute(
            update(REPLICA_ROWS_TABLE)
            .where(REPLICA_ROWS_TABLE.c.primary_key == lamp)
            .values(owner_node=OTHER_NODE)
        )
    with capture.applying(), app.database_runtime.session_local() as session:
        session.get(AuditLamp, lamp).state = "off"
        session.commit()
    assert record_unlogged_rows(app.network) == 0


def test_the_audit_reads_and_writes_in_pages(app, monkeypatch) -> None:
    from stackemic.runtime.network.replication import audit

    monkeypatch.setattr(audit, "PAGE_ROWS", 2)
    lamps = [new_lamp(app) for _ in range(5)]
    with capture.applying(), app.database_runtime.session_local() as session:
        for lamp in lamps:
            session.get(AuditLamp, lamp).state = "off"
        session.commit()
    assert record_unlogged_rows(app.network) == 5
    assert all(lamp_changes(app, lamp)[-1][1]["state"] == "off" for lamp in lamps)


def test_rows_that_resend_records_again_need_no_audit_record(app) -> None:
    lamp = new_lamp(app)
    set_state(app, lamp, "off")
    age_log(app)
    assert resend_stale_rows(app.network) == 1
    assert record_unlogged_rows(app.network) == 0


# ---------------------------------------------------------------- convergence


def bypass_capture(app, pk: str, title: str) -> None:
    with capture.applying(), app.database_runtime.session_local() as session:
        session.get(SyncOwned, pk).title = title
        session.commit()


def lose_record(app, pk: str, title: str) -> None:
    edit(app, SyncOwned, pk, title=title)
    with app.database_runtime.engine.begin() as connection:
        newest = connection.execute(
            select(CHANGES_TABLE.c.log_position)
            .where(CHANGES_TABLE.c.primary_key == pk)
            .order_by(CHANGES_TABLE.c.origin_seq.desc())
            .limit(1)
        ).scalar_one()
        connection.execute(delete(CHANGES_TABLE).where(CHANGES_TABLE.c.log_position == newest))


@pytest.mark.parametrize("unlogged_write", [bypass_capture, lose_record])
async def test_a_replica_that_was_away_converges_after_the_owner_restarts(
    mesh, unlogged_write
) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    pk = add(a, SyncOwned, title="running")
    await wait_until(lambda: contents(b, "sync_owned").get(pk, {}).get("title") == "running")
    await b.network.stop()
    mesh.started.remove(b)
    unlogged_write(a, pk, "exited")
    a = await mesh.restart(a)
    await mesh.start(a)
    b = await mesh.restart(b)
    await mesh.start(b)
    await wait_until(lambda: contents(b, "sync_owned").get(pk, {}).get("title") == "exited")


async def test_a_running_owner_records_an_unlogged_write_in_its_compaction_round(mesh) -> None:
    a, b = mesh.node(), mesh.node()
    mesh.link()
    await mesh.start(a, b)
    pk = add(a, SyncOwned, title="running")
    await wait_until(lambda: contents(b, "sync_owned").get(pk, {}).get("title") == "running")
    bypass_capture(a, pk, "exited")
    await wait_until(
        lambda: contents(b, "sync_owned").get(pk, {}).get("title") == "exited", timeout=10
    )


async def test_a_failing_audit_stops_neither_the_start_nor_the_compaction(
    mesh, monkeypatch
) -> None:
    def broken(_runtime) -> int:
        raise RuntimeError("audit broke")

    compacted: list[int] = []
    original = sync.compact

    def counted(runtime, *args, **kwargs):
        compacted.append(1)
        return original(runtime, *args, **kwargs)

    monkeypatch.setattr(runtime_module, "record_unlogged_rows", broken)
    monkeypatch.setattr(sync, "record_unlogged_rows", broken)
    monkeypatch.setattr(sync, "compact", counted)
    a = mesh.node()
    await mesh.start(a)
    assert a.network.api.running is True
    await wait_until(lambda: bool(compacted), timeout=10)
