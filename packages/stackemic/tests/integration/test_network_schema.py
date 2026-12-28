from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from stackemic.mesh.schema import NETWORK_STATE_TABLE, network_schema_tables
from stackemic.runtime.network.node_state import seed_network_state

NODE = "a" * 64
NODE_ID = NODE


@pytest.fixture
def engine(tmp_path: Path):
    return create_engine(f"sqlite:///{tmp_path / 'net.db'}")


def stamp_network_schema(engine, node_id: str) -> None:
    """Create the network tables and seed the node state row, as bootstrap startup does."""

    for table in network_schema_tables():
        table.create(engine, checkfirst=True)
    seed_network_state(engine, node_id)


def test_seed_writes_the_state_row_once_and_keeps_its_clock(engine) -> None:
    for table in network_schema_tables():
        table.create(engine)

    seed_network_state(engine, NODE_ID)
    with engine.begin() as connection:
        connection.execute(text("UPDATE _stackemic_network_state SET next_seq = 7"))
    seed_network_state(engine, NODE_ID)

    with engine.connect() as connection:
        rows = connection.execute(NETWORK_STATE_TABLE.select()).all()
    assert [(row.node_id, row.next_seq) for row in rows] == [(NODE_ID, 7)]
    assert rows[0].log_epoch


def _tables():
    return {table.name: table for table in network_schema_tables()}


def test_changes_carry_a_required_signature_over_the_values() -> None:
    table = _tables()["_stackemic_changes"]
    assert table.c.signature.nullable is False
    assert {column.name for column in table.columns} == {
        "log_position",
        "origin_node",
        "origin_seq",
        "hlc",
        "tenant",
        "table_name",
        "primary_key",
        "op",
        "columns",
        "schema_fingerprint",
        "signature",
        "txn_seq",
        "lane",
        "received_at",
    }


def test_the_change_log_has_a_local_position_and_a_unique_origin_sequence() -> None:
    table = _tables()["_stackemic_changes"]
    assert [column.name for column in table.primary_key.columns] == ["log_position"]
    uniques = [
        [column.name for column in constraint.columns]
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    ]
    assert ["origin_node", "origin_seq"] in uniques


def test_a_log_position_is_never_reused_after_the_newest_change_is_deleted(engine) -> None:
    stamp_network_schema(engine, NODE_ID)
    insert = (
        "INSERT INTO _stackemic_changes (origin_node, origin_seq, hlc, tenant, table_name,"
        " primary_key, op, columns, schema_fingerprint, signature, txn_seq, lane, received_at)"
        " VALUES ('n', ?, 'h', NULL, 't', 'p', 'insert', '{}', 'f', 's', 1, 'bulk', 1.0)"
    )
    with engine.begin() as connection:
        connection.exec_driver_sql(insert, (1,))
        connection.exec_driver_sql(insert, (2,))
        connection.exec_driver_sql("DELETE FROM _stackemic_changes WHERE origin_seq = 2")
        connection.exec_driver_sql(insert, (3,))
        positions = [
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT log_position FROM _stackemic_changes ORDER BY origin_seq"
            )
        ]
    assert positions == [1, 3]


def test_stamping_gives_every_new_log_its_own_epoch(tmp_path) -> None:
    epochs = []
    for name in ("one", "two"):
        other = create_engine(f"sqlite:///{tmp_path / (name + '.sqlite3')}")
        try:
            stamp_network_schema(other, NODE_ID)
            with other.connect() as connection:
                epochs.append(
                    connection.exec_driver_sql(
                        "SELECT log_epoch FROM _stackemic_network_state"
                    ).scalar_one()
                )
        finally:
            other.dispose()
    assert epochs[0] != epochs[1] and all(epochs)


def test_a_cursor_is_kept_per_peer_with_the_epoch_the_tenant_and_the_plan() -> None:
    table = _tables()["_stackemic_replica_cursors"]
    assert [column.name for column in table.primary_key.columns] == ["peer_node", "lane"]
    assert {column.name for column in table.columns} == {
        "peer_node",
        "lane",
        "epoch",
        "after_position",
        "tenant",
        "plan_digest",
    }
    assert table.c.tenant.nullable is True and table.c.plan_digest.nullable is False


def test_certificates_live_in_their_own_table_not_in_the_address_book() -> None:
    tables = _tables()
    assert "certificate" not in tables["_stackemic_network_nodes"].c
    assert {column.name for column in tables["_stackemic_network_certificates"].columns} == {
        "node_id",
        "certificate",
        "updated_at",
    }
    assert tables["_stackemic_replica_rows"].c.owner_node.nullable is True


def test_the_quarantine_has_a_retry_time_and_the_row_key(engine) -> None:
    stamp_network_schema(engine, NODE_ID)
    with engine.connect() as connection:
        columns = {
            row[1]: bool(row[3])
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(_stackemic_replica_quarantine)"
            )
        }
        indexes = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA index_list(_stackemic_replica_quarantine)"
            )
        }
    assert columns["next_attempt_at"] and columns["table_name"] and columns["primary_key"]
    assert {
        "ix_stackemic_replica_quarantine_due",
        "ix_stackemic_replica_quarantine_row",
        "ix_stackemic_replica_quarantine_age",
    } <= indexes


class _Recorder:
    """A session stand-in that keeps the statements that it runs."""

    def __init__(self, session) -> None:
        self.session = session
        self.statements: list = []

    def execute(self, statement, *args, **kwargs):
        self.statements.append(statement)
        return self.session.execute(statement, *args, **kwargs)


def _plan_of(connection, statement) -> str:
    sql = str(statement.compile(dialect=connection.dialect, compile_kwargs={"literal_binds": True}))
    return " ".join(row[3] for row in connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}"))


@pytest.mark.parametrize("function", ["has_stale_rows", "prune_old"])
def test_the_age_check_of_the_quarantine_uses_the_age_index(engine, function) -> None:
    from sqlalchemy.orm import Session
    from stackemic.runtime.network.replication import quarantine

    stamp_network_schema(engine, NODE_ID)
    with Session(engine) as session:
        recorder = _Recorder(session)
        getattr(quarantine, function)(recorder, 1.0e9)
    assert len(recorder.statements) == 1
    with engine.connect() as connection:
        plan = _plan_of(connection, recorder.statements[0])
    assert "ix_stackemic_replica_quarantine_age" in plan
    assert plan.startswith("SEARCH")
