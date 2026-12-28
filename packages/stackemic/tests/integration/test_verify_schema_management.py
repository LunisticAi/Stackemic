"""Schema startup: bootstrap runs alembic upgrade heads, verify only reads alembic_version."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from stackemic import GET, BaseModel, JobsConfig, SchemaManagementConfig, Stack, Stackemic, job
from stackemic.databases import SQLite
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.internal.health import build_readiness_result
from stackemic.runtime.services.schema_management import resolve_schema_management_config
from stackemic.runtime.services.schema_management.errors import SchemaValidationError
from stackemic.schema import Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._schema_instance import write_notes_revision

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

VerifyRecord = type(
    "VerifyRecord",
    (BaseModel,),
    {
        "__tablename__": "verify_records",
        "__annotations__": {"name": Mapped[str]},
        "name": mapped_column(String(100), nullable=False),
    },
)
_VerifyStackBase = Stack(VerifyRecord)


RECORDS_REVISION = '''\
"""verify records"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "v0001"
down_revision = "n0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "verify_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("verify_records")
'''


def _write_revisions(project_root: Path) -> None:
    """Write the revisions that create every table of `VerifyStack`."""

    write_notes_revision(project_root)
    (project_root / "migrations" / "versions" / "v0001_verify_records.py").write_text(
        RECORDS_REVISION, encoding="utf-8"
    )


def _list_records(self) -> list[dict[str, str]]:
    return []


async def _deliver(self, name: str) -> None:
    del self, name


VerifyStack = type(
    "VerifyStack",
    (_VerifyStackBase,),
    {"list_records": GET("list")(_list_records), "deliver": job(_deliver)},
)


def _runtime(database_path: Path, *, schema: str, jobs: bool = False) -> Stackemic:
    options: dict[str, object] = {"jobs": JobsConfig()} if jobs else {}
    return Stackemic(
        "verify-runtime",
        stacks=[VerifyStack],
        database=SQLite(str(database_path)),
        mode="dev" if schema == "bootstrap" else "prod",
        schema_management=SchemaManagementConfig(mode=schema),
        project_root=database_path.parent,
        **options,
    )


def _start(database_path: Path, *, schema: str, jobs: bool = False) -> None:
    runtime = _runtime(database_path, schema=schema, jobs=jobs)
    try:
        initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()


def _current_database(tmp_path: Path, *, jobs: bool = False) -> Path:
    """A database that bootstrap startup brought to the revisions of a project."""

    _write_revisions(tmp_path)
    database_path = tmp_path / "app.db"
    _start(database_path, schema="bootstrap", jobs=jobs)
    return database_path


def _query(database_path: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(database_path)) as connection:
        return [tuple(row) for row in connection.execute(sql).fetchall()]


def _versions(database_path: Path) -> set[str]:
    return {str(row[0]) for row in _query(database_path, "SELECT version_num FROM alembic_version")}


def test_bootstrap_creates_framework_tables_through_alembic(tmp_path: Path) -> None:
    _write_revisions(tmp_path)
    database_path = tmp_path / "app.db"

    _start(database_path, schema="bootstrap", jobs=True)

    assert {"hotswap_0001", "jobs_0002", "mesh_0006"} <= _versions(database_path)
    tables = {row[0] for row in _query(database_path, "SELECT name FROM sqlite_master")}
    assert {"_stackemic_jobs", "verify_records"} <= tables
    assert "_stackemic_job_schema" not in tables


def test_bootstrap_applies_application_revisions_when_present(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path)

    assert "v0001" in _versions(database_path)
    assert _query(database_path, "SELECT name FROM sqlite_master WHERE name = 'notes'")
    assert _query(database_path, "SELECT name FROM sqlite_master WHERE name = 'verify_records'")


def test_bootstrap_warns_with_the_alembic_revision_command_when_models_are_ahead(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_notes_revision(tmp_path)
    database_path = tmp_path / "app.db"

    with caplog.at_level("WARNING", logger="stackemic.schema"):
        _start(database_path, schema="bootstrap")

    assert 'alembic revision --autogenerate -m "<change>"' in caplog.text
    assert _query(database_path, "SELECT name FROM sqlite_master WHERE name = 'notes'")


def test_verify_startup_reads_only(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path, jobs=True)
    before = database_path.read_bytes()

    _start(database_path, schema="verify", jobs=True)
    _start(database_path, schema="verify", jobs=True)

    assert database_path.read_bytes() == before


def test_verify_application_lifespan_leaves_the_database_unchanged(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path)
    before = database_path.read_bytes()

    first = _runtime(database_path, schema="verify")
    second = _runtime(database_path, schema="verify")
    with TestClient(first.app), TestClient(second.app):
        pass

    assert database_path.read_bytes() == before


def test_verify_startup_refuses_a_pending_database_with_the_upgrade_command(
    tmp_path: Path,
) -> None:
    write_notes_revision(tmp_path)
    database_path = tmp_path / "app.db"
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER)")
    before = database_path.read_bytes()

    runtime = _runtime(database_path, schema="verify")
    try:
        with pytest.raises(SchemaValidationError) as raised:
            initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert raised.value.code == "schema_not_ready"
    assert "stackemic migrate upgrade --app" in str(raised.value)
    assert "alembic upgrade heads" in str(raised.value)
    assert database_path.read_bytes() == before


def test_verify_startup_refuses_a_project_without_revisions(tmp_path: Path) -> None:
    database_path = tmp_path / "app.db"

    runtime = _runtime(database_path, schema="verify")
    try:
        with pytest.raises(SchemaValidationError) as raised:
            initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert raised.value.code == "schema_revisions_missing"
    assert "stackemic migrate init --app" in str(raised.value)
    assert 'alembic revision --autogenerate -m "initial schema"' in str(raised.value)
    assert "alembic upgrade heads" in str(raised.value)
    assert not database_path.exists()


def test_verify_startup_of_a_copied_database(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _current_database(source)

    copied = tmp_path / "copied"
    shutil.copytree(source, copied)

    _start(copied / "app.db", schema="verify")


def test_verify_startup_refuses_a_missing_framework_revision(
    tmp_path: Path,
) -> None:
    database_path = _current_database(tmp_path, jobs=True)
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute("DELETE FROM alembic_version WHERE version_num = 'jobs_0002'")
    before = database_path.read_bytes()

    runtime = _runtime(database_path, schema="verify", jobs=True)
    try:
        with pytest.raises(SchemaValidationError, match="jobs_0002") as raised:
            initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert raised.value.code == "schema_not_ready"
    assert database_path.read_bytes() == before


def _move_jobs_row_to_the_old_framework_table(database_path: Path) -> None:
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute("DELETE FROM alembic_version WHERE version_num = 'jobs_0002'")
        connection.execute(
            "CREATE TABLE _stackemic_framework_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        connection.execute("INSERT INTO _stackemic_framework_version VALUES ('jobs_0002')")


def test_verify_startup_names_the_old_version_tables_and_the_fenced_upgrade(
    tmp_path: Path,
) -> None:
    database_path = _current_database(tmp_path, jobs=True)
    _move_jobs_row_to_the_old_framework_table(database_path)
    before = database_path.read_bytes()

    runtime = _runtime(database_path, schema="verify", jobs=True)
    try:
        with pytest.raises(SchemaValidationError) as raised:
            initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert raised.value.code == "schema_not_ready"
    message = str(raised.value)
    assert "_stackemic_framework_version" in message
    assert "stackemic migrate upgrade --app" in message
    assert database_path.read_bytes() == before


def test_bootstrap_startup_moves_the_old_version_tables(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path, jobs=True)
    _move_jobs_row_to_the_old_framework_table(database_path)

    _start(database_path, schema="bootstrap", jobs=True)

    assert "jobs_0002" in _versions(database_path)
    tables = {str(row[0]) for row in _query(database_path, "SELECT name FROM sqlite_master")}
    assert "_stackemic_framework_version" not in tables
    _start(database_path, schema="verify", jobs=True)


def test_bootstrap_startup_drops_old_rows_that_are_ancestors_of_recorded_revisions(
    tmp_path: Path,
) -> None:
    """alembic_version holds v0001; the old table still holds its ancestor n0001."""

    database_path = _current_database(tmp_path, jobs=True)
    heads = _versions(database_path)
    assert "v0001" in heads
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            "CREATE TABLE _stackemic_framework_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        connection.execute(
            "INSERT INTO _stackemic_framework_version VALUES ('core_0001'), ('jobs_0002'), ('n0001')"
        )

    _start(database_path, schema="bootstrap", jobs=True)
    _start(database_path, schema="bootstrap", jobs=True)

    assert _versions(database_path) == heads
    tables = {str(row[0]) for row in _query(database_path, "SELECT name FROM sqlite_master")}
    assert "_stackemic_framework_version" not in tables
    _start(database_path, schema="verify", jobs=True)


def test_in_memory_database_without_revisions_gets_the_model_tables(tmp_path: Path) -> None:
    runtime = Stackemic(
        "verify-in-memory",
        stacks=[VerifyStack],
        database=SQLite(),
        mode="dev",
        project_root=tmp_path,
    )
    try:
        initialize_managed_schema_if_needed(runtime)
        with runtime.database_runtime.engine.connect() as connection:
            tables = {
                row[0]
                for row in connection.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
    finally:
        runtime.database_runtime.engine.dispose()
    assert "verify_records" in tables


def test_in_memory_database_starts_in_verify_mode_without_revisions(tmp_path: Path) -> None:
    from stackemic.tooling.testing.helpers import testing_database_for

    runtime = Stackemic(
        "verify-in-memory",
        stacks=[VerifyStack],
        database=testing_database_for([VerifyStack]),
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
        project_root=tmp_path,
    )
    try:
        initialize_managed_schema_if_needed(runtime)
        with runtime.database_runtime.engine.connect() as connection:
            tables = {
                row[0]
                for row in connection.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
    finally:
        runtime.database_runtime.engine.dispose()
    assert "verify_records" in tables


def test_verify_missing_database_fails_without_creating_parent(tmp_path: Path) -> None:
    database_path = tmp_path / "missing-parent" / "app.db"
    write_notes_revision(database_path.parent.parent)

    runtime = Stackemic(
        "verify-runtime",
        stacks=[VerifyStack],
        database=SQLite(str(database_path)),
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
        project_root=tmp_path,
    )
    with pytest.raises(SchemaValidationError) as raised, TestClient(runtime.app):
        pass

    assert raised.value.code == "database_missing"
    assert raised.value.inspection.database_issue is not None
    assert not database_path.exists()
    assert not database_path.parent.exists()


@pytest.mark.asyncio
async def test_readiness_reports_post_startup_drift_without_details(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path)
    runtime = _runtime(database_path, schema="verify")
    try:
        initialize_managed_schema_if_needed(runtime)
        _, ready_status = await build_readiness_result(runtime)
        assert ready_status == 200
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute(
                "UPDATE alembic_version SET version_num = 'operator_edit' WHERE version_num = 'v0001'"
            )

        payload, status_code = await build_readiness_result(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert status_code == 503
    assert payload["code"] == "schema_not_ready"
    assert "operator_edit" not in str(payload)
    assert "stackemic migrate upgrade --app" in payload["hint"]


def test_schema_management_mapping_accepts_only_the_mode() -> None:
    assert resolve_schema_management_config({"mode": "verify"}).mode == "verify"
    for removed in ("validation", "require_existing", "alembic_version_table", "unmanaged"):
        with pytest.raises(TypeError, match=removed):
            resolve_schema_management_config({"mode": "verify", removed: None})


def _break_revisions(project_root: Path) -> None:
    (project_root / "migrations" / "versions" / "broken.py").write_text(
        "revision = 'broken'\ndef upgrade(:\n", encoding="utf-8"
    )


def test_verify_startup_refuses_an_invalid_revision_set_without_writing(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path)
    _break_revisions(tmp_path)
    before = database_path.read_bytes()

    runtime = _runtime(database_path, schema="verify")
    try:
        with pytest.raises(SchemaValidationError) as raised:
            initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert raised.value.code == "migration_alembic_failed"
    assert database_path.read_bytes() == before


@pytest.mark.asyncio
async def test_readiness_reports_an_invalid_revision_set_as_not_ready(tmp_path: Path) -> None:
    database_path = _current_database(tmp_path)
    runtime = _runtime(database_path, schema="verify")
    try:
        initialize_managed_schema_if_needed(runtime)
        _break_revisions(tmp_path)

        payload, status_code = await build_readiness_result(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    assert status_code == 503
    assert payload["code"] == "schema_not_ready"


def test_verify_startup_of_a_database_from_a_newer_release_names_the_rollback(
    tmp_path: Path,
) -> None:
    database_path = _current_database(tmp_path, jobs=True)
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            "INSERT INTO alembic_version (version_num) VALUES ('newer_release_0001')"
        )
    before = database_path.read_bytes()

    runtime = _runtime(database_path, schema="verify", jobs=True)
    try:
        with pytest.raises(SchemaValidationError) as raised:
            initialize_managed_schema_if_needed(runtime)
    finally:
        runtime.database_runtime.engine.dispose()

    message = str(raised.value)
    assert raised.value.code == "schema_not_ready"
    assert "newer_release_0001" in message
    assert "newer release" in message
    assert "restore the backup" in message
    assert "stackemic migrate upgrade" not in message
    assert database_path.read_bytes() == before


def test_in_memory_databases_of_one_project_start_side_by_side(tmp_path: Path) -> None:
    """Each process owns its in-memory database, so no lock is shared between them."""

    from stackemic.runtime.services.schema_management.context import resolve_schema_context
    from stackemic.runtime.services.schema_management.locking import _schema_bootstrap_lock
    from stackemic.tooling.testing.helpers import testing_database_for

    def in_memory() -> Stackemic:
        return Stackemic(
            "verify-in-memory",
            stacks=[VerifyStack],
            database=testing_database_for([VerifyStack]),
            mode="dev",
            schema_management=SchemaManagementConfig(mode="bootstrap"),
            project_root=tmp_path,
        )

    holder, starter = in_memory(), in_memory()
    try:
        with _schema_bootstrap_lock(resolve_schema_context(holder)):
            initialize_managed_schema_if_needed(starter)
    finally:
        holder.database_runtime.engine.dispose()
        starter.database_runtime.engine.dispose()


def test_bootstrap_waits_for_a_concurrent_bootstrap_of_the_same_database(tmp_path: Path) -> None:
    import threading
    import time

    from stackemic.runtime.services.schema_management.context import resolve_schema_context
    from stackemic.runtime.services.schema_management.locking import _schema_bootstrap_lock

    _write_revisions(tmp_path)
    database_path = tmp_path / "app.db"
    holder, starter = (
        _runtime(database_path, schema="bootstrap"),
        _runtime(database_path, schema="bootstrap"),
    )
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with _schema_bootstrap_lock(resolve_schema_context(holder)):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(10)
        threading.Timer(0.5, release.set).start()
        started = time.monotonic()
        initialize_managed_schema_if_needed(starter)
        assert time.monotonic() - started >= 0.4
    finally:
        release.set()
        thread.join(10)
        holder.database_runtime.engine.dispose()
        starter.database_runtime.engine.dispose()
    assert "verify_records" in {
        row[0] for row in _query(database_path, "SELECT name FROM sqlite_master")
    }


def test_sqlite_uri_database_is_upgraded_and_verified_in_its_own_file(tmp_path: Path) -> None:
    _write_revisions(tmp_path)
    (tmp_path / "data").mkdir()

    def runtime(schema: str) -> Stackemic:
        return Stackemic(
            "verify-runtime",
            stacks=[VerifyStack],
            database=SQLite(db_url="sqlite:///file:data/app%20db.sqlite3?uri=true"),
            mode="dev" if schema == "bootstrap" else "prod",
            schema_management=SchemaManagementConfig(mode=schema),
            project_root=tmp_path,
        )

    for schema in ("bootstrap", "verify"):
        instance = runtime(schema)
        try:
            initialize_managed_schema_if_needed(instance)
        finally:
            instance.database_runtime.engine.dispose()

    database_path = tmp_path / "data" / "app db.sqlite3"
    assert "v0001" in _versions(database_path)
    assert not [path for path in tmp_path.rglob("*") if "file:" in path.name]
