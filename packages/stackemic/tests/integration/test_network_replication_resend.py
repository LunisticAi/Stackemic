"""Recording again the rows that a node wrote under an earlier replication plan."""

from __future__ import annotations

import json
import time

from sqlalchemy import select, update
from stackemic.mesh.schema import CHANGES_TABLE, REPLICA_COLUMNS_TABLE, REPLICA_ROWS_TABLE
from stackemic.runtime.network.replication import sync
from stackemic.runtime.network.replication.apply import apply_batch
from stackemic.runtime.network.replication.resend import resend_stale_rows
from stackemic.runtime.network.replication.signing import SIGNED_FIELDS, seal

from .test_network_replication_apply import (
    ApplyOwned,
    ApplyShared,
    announce,
    certify,
    make_app,
    table_rows,
)

OLD = "0" * 64
SIGNED = tuple(name for name in SIGNED_FIELDS if name != "signature")


def write(app, model, pk: str, **values) -> None:
    with app.database_runtime.session_local() as session:
        row = session.get(model, pk)
        if row is None:
            session.add(model(id=pk, **values))
        else:
            for name, value in values.items():
                setattr(row, name, value)
        session.commit()


def remove(app, model, pk: str) -> None:
    with app.database_runtime.session_local() as session:
        session.delete(session.get(model, pk))
        session.commit()


def age_log(app) -> None:
    """Mark every change of the log as written under an earlier plan, signed again by its node."""

    with app.database_runtime.engine.begin() as connection:
        rows = connection.execute(select(CHANGES_TABLE)).mappings().all()
        for row in rows:
            unsigned = {name: row[name] for name in SIGNED}
            unsigned["columns"] = json.loads(row["columns"])
            unsigned["schema_fingerprint"] = OLD
            sealed = seal(app.network.node_seed, unsigned)
            connection.execute(
                update(CHANGES_TABLE)
                .where(CHANGES_TABLE.c.log_position == row["log_position"])
                .values(schema_fingerprint=OLD, signature=sealed["signature"])
            )


def own_changes(app, *, fingerprint: str) -> list[dict]:
    with app.database_runtime.engine.connect() as connection:
        rows = connection.execute(
            select(CHANGES_TABLE)
            .where(
                CHANGES_TABLE.c.origin_node == app.network.node_id,
                CHANGES_TABLE.c.schema_fingerprint == fingerprint,
            )
            .order_by(CHANGES_TABLE.c.origin_seq)
        ).mappings()
        return [{**row, "columns": json.loads(row["columns"])} for row in rows]


def test_a_node_records_again_the_values_it_wrote_under_an_earlier_plan(tmp_path) -> None:
    app = make_app(tmp_path)
    write(app, ApplyShared, "s1", title="kept", body="kept body")
    write(app, ApplyOwned, "o1", title="owned", body="owned body")
    write(app, ApplyShared, "gone", title="x")
    remove(app, ApplyShared, "gone")
    age_log(app)
    clocks_before = replica_clocks(app)
    plan = app.network.replication_plan
    assert resend_stale_rows(app.network) == 3
    fresh = {
        (row["table_name"], row["primary_key"]): row
        for row in own_changes(app, fingerprint=plan.get("apply_shared").fingerprint)
        + own_changes(app, fingerprint=plan.get("apply_owned").fingerprint)
    }
    shared = fresh[("apply_shared", "s1")]
    assert shared["op"] == "update"
    assert shared["columns"]["title"] == "kept"
    assert shared["columns"]["body"] == "kept body"
    owned = fresh[("apply_owned", "o1")]
    assert owned["op"] == "insert"
    assert owned["columns"]["id"] == "o1"
    assert owned["columns"]["title"] == "owned"
    assert fresh[("apply_shared", "gone")]["op"] == "delete"
    # Each change keeps the clock of the value it records again, and the row clocks stay.
    old = {
        (row["table_name"], row["primary_key"]): row["hlc"]
        for row in own_changes(app, fingerprint=OLD)
    }
    assert shared["hlc"] == old[("apply_shared", "s1")]
    assert owned["hlc"] == old[("apply_owned", "o1")]
    assert fresh[("apply_shared", "gone")]["hlc"] == old[("apply_shared", "gone")]
    assert replica_clocks(app) == clocks_before
    # The clocks are recorded under the current plan now: the next start records nothing.
    assert resend_stale_rows(app.network) == 0


def test_only_the_values_of_old_changes_are_recorded_again(tmp_path) -> None:
    app = make_app(tmp_path)
    write(app, ApplyShared, "s1", title="old title", body="old body")
    age_log(app)
    write(app, ApplyShared, "s1", title="new title")
    assert resend_stale_rows(app.network) == 1
    current = app.network.replication_plan.get("apply_shared").fingerprint
    *_, last = own_changes(app, fingerprint=current)
    assert last["op"] == "update"
    assert "title" not in last["columns"]
    assert last["columns"]["body"] == "old body"


def test_an_owned_row_with_several_old_clocks_is_recorded_again_once(tmp_path) -> None:
    app = make_app(tmp_path)
    write(app, ApplyOwned, "o1", title="first", body="first body")
    time.sleep(0.005)
    write(app, ApplyOwned, "o1", title="second")
    age_log(app)
    assert resend_stale_rows(app.network) == 1
    current = app.network.replication_plan.get("apply_owned").fingerprint
    ops = [(row["op"], sorted(row["columns"])) for row in own_changes(app, fingerprint=current)]
    assert ops[0][0] == "insert"
    assert len(ops) == 2 and ops[1][0] == "update" and "title" in ops[1][1]
    assert "body" not in ops[1][1]
    assert resend_stale_rows(app.network) == 0


def test_a_value_recorded_again_never_overwrites_a_newer_value_of_another_node(tmp_path) -> None:
    writer = make_app(tmp_path, "writer")
    peer = make_app(tmp_path, "peer")
    write(writer, ApplyShared, "s1", title="writer title", body="writer body")
    age_log(writer)
    time.sleep(0.005)
    # The peer writes the same row later; the writer has not received that value.
    write(peer, ApplyShared, "s1", title="peer title", body="peer body")
    time.sleep(0.005)
    resend_stale_rows(writer.network)

    announce(peer, writer.network.node_id, writer.network.replication_plan.digest)
    certify(peer, writer.network.node_id, tenant=None)
    apply_batch(peer.network, log_of(writer))
    row = table_rows(peer, ApplyShared)["s1"]
    assert (row["title"], row["body"]) == ("peer title", "peer body")


def test_a_peer_that_lost_the_insert_gets_the_whole_row_back(tmp_path) -> None:
    """The writer's insert never applied on the peer; its later update did (empty columns)."""

    writer = make_app(tmp_path, "writer")
    peer = make_app(tmp_path, "peer")
    write(writer, ApplyShared, "r1", title="Agent 6", body="workspace")
    age_log(writer)
    write(writer, ApplyShared, "r1", title="Agent 6 renamed")

    announce(peer, writer.network.node_id, writer.network.replication_plan.digest)
    certify(peer, writer.network.node_id, tenant=None)
    first = apply_batch(peer.network, log_of(writer))
    assert first.obsolete == 1
    assert table_rows(peer, ApplyShared)["r1"]["body"] == ""
    resend_stale_rows(writer.network)
    apply_batch(peer.network, log_of(writer))
    row = table_rows(peer, ApplyShared)["r1"]
    assert (row["title"], row["body"]) == ("Agent 6 renamed", "workspace")


def replica_clocks(app) -> list[tuple]:
    with app.database_runtime.engine.connect() as connection:
        columns = connection.execute(
            select(REPLICA_COLUMNS_TABLE).order_by(*REPLICA_COLUMNS_TABLE.primary_key)
        ).all()
        rows = connection.execute(
            select(REPLICA_ROWS_TABLE).order_by(*REPLICA_ROWS_TABLE.primary_key)
        ).all()
        return [tuple(row) for row in columns + rows]


def log_of(app) -> list[dict]:
    """The log of ``app`` as a pull answer carries it."""

    with app.database_runtime.engine.connect() as connection:
        rows = connection.execute(
            select(CHANGES_TABLE).order_by(CHANGES_TABLE.c.log_position)
        ).mappings()
        return [sync._wire(row) for row in rows]
