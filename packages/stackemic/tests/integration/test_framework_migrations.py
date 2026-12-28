"""The framework Alembic branches: every database gets them, in the one alembic_version table."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import MetaData, Table, create_engine
from sqlalchemy.orm import sessionmaker
from stackemic.databases.migrations import (
    MigrationError,
    database_engine,
    migration_connection,
    migration_status,
    project_config,
    upgrade_database,
)
from stackemic.mesh.schema import network_schema_tables
from stackemic.runtime.jobs.schema import job_schema_tables
from stackemic.runtime.jobs.store import JobStore
from stackemic.runtime.network.dispatch import DispatchStore
from stackemic.runtime.serve.live.hotswaps import _hotswap_metadata_table
from stackemic.runtime.services.schema_management.target import migration_target

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

APPLICATION_REVISION = '''\
"""application"""

revision = "a0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
'''


def _app(database: Path, *, revisions: bool = False) -> Any:
    if revisions:
        versions = database.parent / "migrations" / "versions"
        versions.mkdir(parents=True, exist_ok=True)
        (versions / "a0001.py").write_text(APPLICATION_REVISION, encoding="utf-8")
    return SimpleNamespace(
        name="app",
        project_root=database.parent,
        database_url=f"sqlite:///{database}",
        _stacks=[],
        _plugin_manager=None,
        merged_applications=(),
    )


def _upgrade(database: Path) -> None:
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            upgrade_database(target, connection, app=app)
    finally:
        engine.dispose()


def _table_of(change: tuple[Any, ...]) -> str | None:
    kind = change[0]
    if kind in {"add_table", "remove_table"}:
        return str(change[1].name)
    if kind in {
        "add_index",
        "remove_index",
        "add_fk",
        "remove_fk",
        "add_constraint",
        "remove_constraint",
    }:
        return getattr(getattr(change[1], "table", None), "name", None)
    return str(change[2])


def _framework_diffs(database: Path, tables: Iterable[Table]) -> list[Any]:
    names = {table.name for table in tables}
    metadata = MetaData()
    for table in tables:
        table.to_metadata(metadata)
    engine = database_engine(database)
    try:
        with engine.connect() as connection:
            diffs = compare_metadata(
                MigrationContext.configure(
                    connection, opts={"compare_type": True, "compare_server_default": True}
                ),
                metadata,
            )
    finally:
        engine.dispose()
    flat = [change for item in diffs for change in (item if isinstance(item, list) else [item])]
    return [change for change in flat if _table_of(change) in names]


def _job_tables() -> list[Table]:
    return list(job_schema_tables())


def _network_tables() -> list[Table]:
    return list(network_schema_tables())


def _scalar(database: Path, sql: str) -> Any:
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute(sql).fetchone()[0]


def _rows(database: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(database)) as connection:
        return [tuple(row) for row in connection.execute(sql).fetchall()]


def _table_names(database: Path) -> set[str]:
    return {
        row[0] for row in _rows(database, "SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _assert_sound(database: Path) -> None:
    assert _rows(database, "PRAGMA foreign_key_check") == []
    assert _scalar(database, "PRAGMA integrity_check") == "ok"


def test_new_database_gets_every_framework_table(tmp_path: Path) -> None:
    database = tmp_path / "new.sqlite3"
    _upgrade(database)
    assert _framework_diffs(database, _job_tables()) == []
    assert _framework_diffs(database, _network_tables()) == []
    assert _framework_diffs(database, [_hotswap_metadata_table()]) == []
    versions = {row[0] for row in _rows(database, "SELECT version_num FROM alembic_version")}
    assert versions == {"jobs_0002", "mesh_0006", "hotswap_0001"}
    assert "_stackemic_framework_version" not in _table_names(database)


def test_jobs_0002_keeps_the_jobs_and_adds_their_requirements(tmp_path: Path) -> None:
    database = tmp_path / "jobs.sqlite3"
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(project_config(target, app=app, connection=connection), "jobs_0001")
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO _stackemic_jobs (id, application, operation, payload, "
            "payload_fingerprint, idempotency_key, state, attempt, max_attempts, available_at, "
            "created_at, updated_at) VALUES ('old', 'app', 'probe', '{}', ?, 'old', 'pending', "
            "0, 3, 1.0, 1.0, 1.0)",
            ("a" * 64,),
        )
        connection.commit()

    _upgrade(database)

    assert _framework_diffs(database, _job_tables()) == []
    engine = database_engine(database)
    try:
        store = JobStore(
            application="app",
            engine=engine,
            session_factory=sessionmaker(engine),
            sqlite_busy_timeout_seconds=5.0,
            node_id=None,
        )
        claim = store.claim(worker_id="worker", lease_seconds=30.0)
    finally:
        engine.dispose()
    assert claim is not None and (claim.id, claim.requirements) == ("old", {})
    _assert_sound(database)


def test_mesh_0002_adds_the_invite_application(tmp_path: Path) -> None:
    database = tmp_path / "invites.sqlite3"
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(project_config(target, app=app, connection=connection), "mesh_0001")
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO _stackemic_network_invites (id, secret_sha256, roles, tenant, expires_at, "
            "used_at, used_by_node, created_at) VALUES ('old', ?, '[\"client\"]', NULL, "
            "9e9, NULL, NULL, 1.0)",
            ("a" * 64,),
        )
        connection.commit()

    _upgrade(database)

    assert _rows(database, "SELECT id FROM _stackemic_network_invites") == []
    columns = {
        row[1]: row for row in _rows(database, "PRAGMA table_info(_stackemic_network_invites)")
    }
    assert columns["application"][3] == 1  # NOT NULL
    assert _framework_diffs(database, _network_tables()) == []
    versions = {row[0] for row in _rows(database, "SELECT version_num FROM alembic_version")}
    assert "mesh_0006" in versions
    _assert_sound(database)


def test_mesh_0003_adds_lanes_and_transaction_ids(tmp_path: Path) -> None:
    database = tmp_path / "lanes.sqlite3"
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(project_config(target, app=app, connection=connection), "mesh_0002")
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection:
        for sequence in (4, 5):
            connection.execute(
                "INSERT INTO _stackemic_changes (origin_node, origin_seq, hlc, tenant, table_name, "
                "primary_key, op, columns, schema_fingerprint, signature, received_at) "
                "VALUES ('n', ?, 'h', NULL, 't', 'k', 'insert', '{}', 'f', 's', 1.0)",
                (sequence,),
            )
        connection.execute(
            "INSERT INTO _stackemic_replica_cursors (peer_node, epoch, after_position, tenant, "
            "plan_digest) VALUES ('peer', 'e', 7, NULL, 'd')"
        )
        connection.execute(
            "INSERT INTO _stackemic_replica_quarantine (origin_node, origin_seq, change, reason, "
            "table_name, primary_key, first_seen_at, attempts, next_attempt_at) "
            "VALUES ('n', 9, '{\"seq\": 9}', 'missing_parent', 't', 'k', 1.0, 0, 1.0)"
        )
        connection.commit()

    _upgrade(database)

    assert _rows(database, "SELECT origin_seq, txn_seq, lane FROM _stackemic_changes") == [
        (4, 4, "bulk"),
        (5, 5, "bulk"),
    ]
    assert _rows(
        database, "SELECT peer_node, lane, after_position FROM _stackemic_replica_cursors"
    ) == [("peer", "bulk", 7)]
    assert (
        _scalar(database, "SELECT json_extract(change, '$.txn') FROM _stackemic_replica_quarantine")
        == 9
    )
    assert "AUTOINCREMENT" in _scalar(
        database, "SELECT sql FROM sqlite_master WHERE name = '_stackemic_changes'"
    )
    indexes = {row[1] for row in _rows(database, "PRAGMA index_list(_stackemic_changes)")}
    assert "ix_stackemic_changes_lane" in indexes
    assert _framework_diffs(database, _network_tables()) == []
    _assert_sound(database)


def test_mesh_0004_renames_roles_replaces_serial_and_adds_grants(tmp_path: Path) -> None:
    database = tmp_path / "access.sqlite3"
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(project_config(target, app=app, connection=connection), "mesh_0003")
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO _stackemic_network_nodes (node_id, roles, address, updated_at) "
            "VALUES ('n', '[\"client\"]', '{}', 1.0)"
        )
        connection.commit()

    _upgrade(database)

    assert _rows(database, "SELECT node_id, permissions FROM _stackemic_network_nodes") == [
        ("n", '["client"]')
    ]
    columns = {
        row[1] for row in _rows(database, "PRAGMA table_info(_stackemic_network_revocations)")
    }
    assert "issued_before" in columns and "serial" not in columns
    assert _rows(database, "SELECT count(*) FROM _stackemic_network_grants") == [(0,)]
    assert _framework_diffs(database, _network_tables()) == []
    _assert_sound(database)


def _database_of_routed_jobs(tmp_path: Path) -> Path:
    """A database at mesh_0004 with one routed job in each situation."""

    database = tmp_path / "moves.sqlite3"
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(project_config(target, app=app, connection=connection), "mesh_0004")
    finally:
        engine.dispose()
    # id, state, generation, claimed_by_node, claim_expires_at, created_at, place_by, completed_at
    jobs = [
        ("queued", "queued", 0, None, None, 100.0, 9e9, None),
        ("unbounded", "queued", 0, None, None, 101.0, None, None),
        ("claimed", "claimed", 1, "runner-node", 9e9, 102.0, 9e9, None),
        ("requeued", "queued", 1, None, None, 103.0, 9e9, None),
        ("finished", "succeeded", 2, "runner-node", None, 104.0, 9e9, 150.0),
    ]
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "INSERT INTO _stackemic_job_dispatch (id, application, operation, payload, "
            "payload_fingerprint, idempotency_key, queue, state, generation, max_attempts, "
            "claimed_by_node, claim_expires_at, request_id, created_at, updated_at, "
            "completed_at, requirements, place_by) VALUES (?, 'app', 'mod.Cls:run', "
            "'{\"n\": 1}', ?, ?, 'runner', ?, ?, 3, ?, ?, 'req', ?, 160.0, ?, '{}', ?)",
            [
                (job, "f" * 64, job, state, generation, node, expires, created, done, place_by)
                for job, state, generation, node, expires, created, place_by, done in jobs
            ],
        )
    return database


def _dispatch_rows(database: Path) -> dict[str, dict[str, Any]]:
    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT * FROM _stackemic_job_dispatch").fetchall()
    return {row["id"]: dict(row) for row in rows}


def test_mesh_0005_adds_the_revision_and_the_offer_time_of_routed_jobs(tmp_path: Path) -> None:
    database = _database_of_routed_jobs(tmp_path)
    before = _dispatch_rows(database)

    _upgrade(database)

    assert "mesh_0006" in _versions(database)
    after = _dispatch_rows(database)
    assert after.keys() == before.keys()
    for job, row in after.items():
        old = before[job]
        assert row.pop("revision") == 0, job
        assert row.pop("offer_at") == old["created_at"], job
        # A job that was claimed once has no placement deadline any more.
        assert row.pop("place_by") == (None if old["generation"] > 0 else old["place_by"]), job
        del old["place_by"]
        assert row == old, job
    columns = _rows(database, "PRAGMA table_info(_stackemic_job_dispatch)")
    # name, NOT NULL, server default
    assert [(column[1], column[3], column[4]) for column in columns[-2:]] == [
        ("revision", 1, "'0'"),
        ("offer_at", 1, None),
    ]
    index = _rows(database, "PRAGMA index_info(ix_stackemic_job_dispatch_claimable)")
    assert [column[2] for column in index] == ["application", "queue", "state", "offer_at"]
    assert _framework_diffs(database, _network_tables()) == []
    _assert_sound(database)


def test_mesh_0006_keeps_grants_and_invites_as_full_members_without_labels(tmp_path: Path) -> None:
    database = tmp_path / "light.sqlite3"
    app = _app(database)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            command.upgrade(project_config(target, app=app, connection=connection), "mesh_0005")
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO _stackemic_network_grants (node_id, application, roles, updated_at) "
            "VALUES ('n', 'app', '[\"admin\"]', 1.0)"
        )
        connection.commit()

    _upgrade(database)

    assert "mesh_0006" in _versions(database)
    assert _rows(
        database,
        "SELECT node_id, roles, member, labels, issued_at, expires_at "
        "FROM _stackemic_network_grants",
    ) == [("n", '["admin"]', "full", "[]", None, None)]
    invites = {row[1] for row in _rows(database, "PRAGMA table_info(_stackemic_network_invites)")}
    assert "labels" in invites
    assert _framework_diffs(database, _network_tables()) == []
    _assert_sound(database)


def test_mesh_0005_upgraded_jobs_are_offered_and_claimed(tmp_path: Path) -> None:
    database = _database_of_routed_jobs(tmp_path)
    _upgrade(database)
    assert "mesh_0006" in _versions(database)
    engine = create_engine(f"sqlite:///{database}")
    store = DispatchStore(
        engine=engine,
        session_factory=sessionmaker(bind=engine),
        application="app",
        node_id="0" * 64,
        claim_lease_seconds=10.0,
    )
    operations = frozenset({"mod.Cls:run"})
    try:
        offers = store.offers(queues=["runner"], labels=frozenset(), operations=operations)
        claimed = store.claim(
            caller="a" * 64,
            dispatch_id="queued",
            revision=0,
            queues=["runner"],
            labels=frozenset(),
            operations=operations,
            now=200.0,
        )
    finally:
        engine.dispose()

    assert [(offer["dispatch_id"], offer["revision"]) for offer in offers] == [
        ("queued", 0),
        ("unbounded", 0),
        ("requeued", 0),
    ]
    assert claimed is not None
    assert (claimed["dispatch_id"], claimed["generation"]) == ("queued", 1)


def test_every_database_gets_the_framework_tables_beside_its_own(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO notes VALUES (1)")

    _upgrade(database)

    assert _rows(database, "SELECT id FROM notes") == [(1,)]
    assert {"_stackemic_jobs", "_stackemic_hotswap_metadata"} <= _table_names(database)
    _assert_sound(database)


def test_upgrade_names_an_unknown_revision(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    _upgrade(database)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("INSERT INTO alembic_version VALUES ('core_0001')")

    with pytest.raises(MigrationError) as raised:
        _upgrade(database)

    assert raised.value.code == "migration_alembic_failed"
    assert "core_0001" in raised.value.message


def _old_layout_database(tmp_path: Path) -> tuple[Path, Any]:
    """A database of a release before the one version table: framework heads in their own table."""

    database = tmp_path / "old.sqlite3"
    app = _app(database, revisions=True)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            config = project_config(target, app=app, connection=connection)
            for revision in ("jobs_0001", "mesh_0001", "a0001"):
                command.upgrade(config, revision)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DELETE FROM alembic_version WHERE version_num != 'a0001'")
        connection.execute(
            "CREATE TABLE _stackemic_framework_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        connection.execute(
            "INSERT INTO _stackemic_framework_version VALUES ('jobs_0001'), ('mesh_0001'), "
            "('core_0001')"
        )
        connection.execute("CREATE TABLE _stackemic_model_schema (scope VARCHAR(255) PRIMARY KEY)")
        connection.execute("INSERT INTO _stackemic_model_schema VALUES ('application')")
        connection.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        connection.execute("INSERT INTO notes VALUES (1, 'kept'), (2, 'also kept')")
    return database, app


def _upgrade_app(database: Path, app: Any) -> Any:
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            return upgrade_database(migration_target(app), connection, app=app)
    finally:
        engine.dispose()


def test_upgrade_moves_old_version_tables_into_alembic_version(tmp_path: Path) -> None:
    database, app = _old_layout_database(tmp_path)

    result = _upgrade_app(database, app)

    assert result.moved.to_dict() == {
        "removed": [],
        "retired": ["core_0001"],
        "revisions": ["jobs_0001", "mesh_0001"],
        "statements": [
            "INSERT INTO alembic_version (version_num) VALUES ('jobs_0001')",
            "INSERT INTO alembic_version (version_num) VALUES ('mesh_0001')",
            "DROP TABLE _stackemic_framework_version",
            "DROP TABLE _stackemic_model_schema",
        ],
        "tables": ["_stackemic_framework_version", "_stackemic_model_schema"],
    }
    assert result.to_dict()["moved"] == result.moved.to_dict()
    versions = {row[0] for row in _rows(database, "SELECT version_num FROM alembic_version")}
    assert versions == {"a0001", "jobs_0002", "mesh_0006", "hotswap_0001"}
    engine = database_engine(database)
    try:
        with engine.connect() as connection:
            assert migration_status(migration_target(app), connection).is_current
    finally:
        engine.dispose()
    tables = _table_names(database)
    assert "_stackemic_framework_version" not in tables
    assert "_stackemic_model_schema" not in tables
    assert _rows(database, "SELECT id, body FROM notes ORDER BY id") == [
        (1, "kept"),
        (2, "also kept"),
    ]
    assert _framework_diffs(database, _job_tables()) == []
    _assert_sound(database)

    again = _upgrade_app(database, app)

    assert again.changed is False
    assert again.moved.to_dict() == {
        "removed": [],
        "retired": [],
        "revisions": [],
        "statements": [],
        "tables": [],
    }


def test_upgrade_moves_the_version_table_of_a_merged_application(tmp_path: Path) -> None:
    database, app = _old_layout_database(tmp_path)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DROP TABLE alembic_version")
        connection.execute(
            "CREATE TABLE _stackemic_version_catalog (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        connection.execute("INSERT INTO _stackemic_version_catalog VALUES ('a0001')")

    result = _upgrade_app(database, app)

    assert result.moved.revisions == ("a0001", "jobs_0001", "mesh_0001")
    assert "_stackemic_version_catalog" in result.moved.tables
    versions = {row[0] for row in _rows(database, "SELECT version_num FROM alembic_version")}
    assert versions == {"a0001", "jobs_0002", "mesh_0006", "hotswap_0001"}
    assert not any(name.startswith("_stackemic_version_") for name in _table_names(database))


def test_upgrade_refuses_an_old_version_row_that_no_script_knows(tmp_path: Path) -> None:
    database, app = _old_layout_database(tmp_path)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("INSERT INTO _stackemic_framework_version VALUES ('x9999')")
    before = database.read_bytes()

    with pytest.raises(MigrationError) as raised:
        _upgrade_app(database, app)

    assert raised.value.code == "migration_revision_unknown"
    assert raised.value.details == {
        "table": "_stackemic_framework_version",
        "unknown": ["x9999"],
    }
    assert "x9999" in raised.value.message
    assert database.read_bytes() == before


def _database_of_both_tables(
    tmp_path: Path, *, applied: tuple[str, ...], recorded: tuple[str, ...], old: tuple[str, ...]
) -> tuple[Path, Any]:
    """A database whose schema is at `applied`, with `recorded` in alembic_version and `old` in
    _stackemic_framework_version: what an earlier release left when it wrote both tables."""

    database = tmp_path / "both.sqlite3"
    app = _app(database, revisions=True)
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            config = project_config(target, app=app, connection=connection)
            for revision in applied:
                command.upgrade(config, revision)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DELETE FROM alembic_version")
        connection.executemany(
            "INSERT INTO alembic_version VALUES (?)", [(revision,) for revision in recorded]
        )
        connection.execute(
            "CREATE TABLE _stackemic_framework_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        connection.executemany(
            "INSERT INTO _stackemic_framework_version VALUES (?)", [(revision,) for revision in old]
        )
    return database, app


def _versions(database: Path) -> set[str]:
    return {str(row[0]) for row in _rows(database, "SELECT version_num FROM alembic_version")}


def test_move_drops_an_old_row_that_is_an_ancestor_of_a_recorded_revision(tmp_path: Path) -> None:
    database, app = _database_of_both_tables(
        tmp_path,
        applied=("mesh_0002", "jobs_0001", "hotswap_0001", "a0001"),
        recorded=("mesh_0002", "jobs_0001", "hotswap_0001", "a0001"),
        old=("core_0001", "jobs_0001", "mesh_0001"),
    )

    result = _upgrade_app(database, app)

    assert result.moved.revisions == ()
    assert result.moved.removed == ()
    assert result.moved.retired == ("core_0001",)
    assert _versions(database) == {"a0001", "hotswap_0001", "jobs_0002", "mesh_0006"}
    assert "_stackemic_framework_version" not in _table_names(database)
    _assert_sound(database)
    assert _upgrade_app(database, app).changed is False


def test_move_keeps_an_old_row_that_is_newer_than_the_recorded_revision(tmp_path: Path) -> None:
    database, app = _database_of_both_tables(
        tmp_path,
        applied=("mesh_0002", "jobs_0001", "a0001"),
        recorded=("mesh_0001", "a0001"),
        old=("jobs_0001", "mesh_0002"),
    )

    result = _upgrade_app(database, app)

    assert result.moved.revisions == ("jobs_0001", "mesh_0002")
    assert result.moved.removed == ("mesh_0001",)
    assert result.moved.statements[0] == (
        "DELETE FROM alembic_version WHERE version_num = 'mesh_0001'"
    )
    # mesh_0002 is not applied again: the upgrade starts after it.
    assert _versions(database) == {"a0001", "hotswap_0001", "jobs_0002", "mesh_0006"}
    assert _framework_diffs(database, _network_tables()) == []
    _assert_sound(database)


def test_move_drops_a_retired_revision_from_alembic_version(tmp_path: Path) -> None:
    database, app = _database_of_both_tables(
        tmp_path,
        applied=("jobs_0001", "a0001"),
        recorded=("core_0001", "a0001"),
        old=("core_0001", "jobs_0001"),
    )

    result = _upgrade_app(database, app)

    assert result.moved.retired == ("core_0001",)
    assert result.moved.removed == ("core_0001",)
    assert "core_0001" not in _versions(database)
    assert {"a0001", "jobs_0002"} <= _versions(database)


def test_move_keeps_one_row_for_revisions_in_both_tables(tmp_path: Path) -> None:
    database, app = _database_of_both_tables(
        tmp_path,
        applied=("mesh_0004", "jobs_0001", "a0001"),
        recorded=("mesh_0004", "a0001"),
        old=("mesh_0004", "mesh_0001", "jobs_0001"),
    )

    result = _upgrade_app(database, app)

    assert result.moved.revisions == ("jobs_0001",)
    assert result.moved.removed == ()
    assert _versions(database) == {"a0001", "hotswap_0001", "jobs_0002", "mesh_0006"}


def test_refused_move_leaves_both_tables_unchanged(tmp_path: Path) -> None:
    database, app = _database_of_both_tables(
        tmp_path,
        applied=("mesh_0002", "a0001"),
        recorded=("mesh_0002", "a0001"),
        old=("mesh_0001", "x9999"),
    )
    before = database.read_bytes()

    with pytest.raises(MigrationError) as raised:
        _upgrade_app(database, app)

    assert raised.value.code == "migration_revision_unknown"
    assert database.read_bytes() == before
