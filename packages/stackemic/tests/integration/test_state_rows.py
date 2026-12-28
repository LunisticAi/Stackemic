"""Row helpers for framework and plugin state."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, select
from stackemic.mesh import LocalNetwork
from stackemic.mesh.schema import BLOB_HOLDERS_TABLE, CHANGES_TABLE
from stackemic.runtime.network.replication.capture import is_replicated_framework_table
from stackemic.runtime.state_rows import delete_row, insert_row, update_row

from ._network_helpers import make_app, make_network

OTHER_NODE = "f" * 64
PLAIN = Table(
    "state_rows_plain",
    MetaData(),
    Column("id", String(36), primary_key=True),
    Column("value", Integer, nullable=False),
)


def _all(app, table):
    with app.database_runtime.engine.connect() as connection:
        return list(connection.execute(select(table)).mappings())


def test_helpers_write_a_plain_table_on_an_app_without_a_network(tmp_path) -> None:
    app = make_app(tmp_path, "plain", network=None)
    try:
        PLAIN.create(app.database_runtime.engine)
        with app.database_runtime.session_local() as session:
            assert is_replicated_framework_table(session, PLAIN.name) is False
        with app.database_runtime.session_local() as session:
            insert_row(session, PLAIN, {"id": "a", "value": 1})
            update_row(session, PLAIN, "a", {"value": 2})
            insert_row(session, PLAIN, {"id": "b", "value": 3})
            delete_row(session, PLAIN, "b")
            session.commit()
        assert [(row["id"], row["value"]) for row in _all(app, PLAIN)] == [("a", 2)]
    finally:
        app.database_runtime.engine.dispose()


def test_update_row_records_an_update_change_for_a_replicated_framework_table(tmp_path) -> None:
    app = make_app(tmp_path, "net", network=make_network(LocalNetwork()))
    try:
        from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed

        initialize_managed_schema_if_needed(app)
        values = {"id": "h1", "node_id": OTHER_NODE, "sha256": "a" * 64, "tenant": None, "size": 3}
        with app.database_runtime.session_local() as session:
            assert is_replicated_framework_table(session, BLOB_HOLDERS_TABLE.name) is True
            insert_row(session, BLOB_HOLDERS_TABLE, values)
            session.commit()
        with app.database_runtime.session_local() as session:
            update_row(session, BLOB_HOLDERS_TABLE, "h1", {"size": 9})
            session.commit()
        assert [row["size"] for row in _all(app, BLOB_HOLDERS_TABLE)] == [9]
        recorded = [
            row for row in _all(app, CHANGES_TABLE) if row["table_name"] == BLOB_HOLDERS_TABLE.name
        ]
        assert [row["op"] for row in recorded] == ["insert", "update"]
        assert json.loads(recorded[1]["columns"]) == {"size": 9}
        with app.database_runtime.session_local() as session:
            delete_row(session, BLOB_HOLDERS_TABLE, "h1")
            session.commit()
        assert _all(app, BLOB_HOLDERS_TABLE) == []
    finally:
        app.database_runtime.engine.dispose()


def test_update_framework_row_refuses_a_table_that_is_not_a_framework_table(tmp_path) -> None:
    from stackemic.runtime.network.replication.capture import update_framework_row

    app = make_app(tmp_path, "net2", network=make_network(LocalNetwork()))
    try:
        with app.database_runtime.session_local() as session:
            with pytest.raises(ValueError, match="not a replicated framework table"):
                update_framework_row(session, "net_notes", "x", {"title": "y"})
    finally:
        app.database_runtime.engine.dispose()
