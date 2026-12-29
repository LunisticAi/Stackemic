from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from stackemic.databases.backups import DatabaseBackupError
from stackemic.databases.migrations import MigrationError
from stackemic.runtime.application_service import (
    ApplicationRuntimeControlError,
    candidate_runtime_upgrade,
    maintenance_lease,
)
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service import upgrade as runtime_upgrade
from stackemic.runtime.application_service.database_owner import DatabaseOwnership, database_owner
from stackemic.runtime.application_service.service import ServiceLock
from stackemic.runtime.services.schema_management import SchemaManagementConfig
from stackemic.tooling.migrations import upgrade as candidate_application_upgrade
from stackemic.tooling.migrations import upgrade_candidate_application
from stackemic.tooling.migrations.runtime_fence import application_runtime_fence
from stackemic.tooling.testing import isolated_application_runtime

from tools.test_runtime_isolation import use_account_runtime_root

from ._schema_instance import application_instance, upgrade_instance

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _instance(tmp_path: Path, *, upgrade: bool = True) -> tuple[SimpleNamespace, Path]:
    database = tmp_path / "project" / "state.db"
    instance = application_instance(tmp_path / "project", database, revisions=True)
    if upgrade:
        upgrade_instance(instance)
    return instance, database


def _recorded(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT version_num FROM alembic_version").fetchall()
    return {str(row[0]) for row in rows}


def _ready_readiness(migration: dict[str, Any]) -> dict[str, Any]:
    return {
        "artifact_identity": "artifact-identity",
        "runtime_fingerprint": "runtime-fingerprint",
        "runtime_id": "runtime-id",
        "status": "ready",
        "schema_attestation": {
            "database_identity": migration["database_identity"],
            "revisions": list(migration["after"]["recorded"]),
            "verified": True,
        },
    }


def test_upgrade_fails_closed_while_application_runtime_owns_identity_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    home = runtime_paths.runtime_home(instance.name)
    owner = ServiceLock(runtime_paths.service_lock_file(home))
    assert owner.acquire() is True
    try:
        with pytest.raises(MigrationError) as exc_info:
            candidate_application_upgrade.upgrade_application_database(instance)
    finally:
        owner.release()

    assert exc_info.value.code == "migration_runtime_active"
    # The stop found a lock owner without an answering endpoint, so it stopped nothing.
    assert exc_info.value.details == {"runtime_code": "application_runtime_active_unreachable"}
    assert _sha256(database) == before


def test_upgrade_refuses_while_a_runtime_of_another_profile_owns_the_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    other_home = runtime_paths.profile_runtime_home(instance.name, "dev-checkout-0123456789")
    owner = DatabaseOwnership(
        database,
        application=instance.name,
        profile="dev-checkout-0123456789",
        runtime_home=other_home,
    )
    owner.acquire()
    try:
        with pytest.raises(MigrationError) as exc_info:
            candidate_application_upgrade.upgrade_application_database(instance)
    finally:
        owner.release()

    assert exc_info.value.code == "migration_database_owned"
    assert exc_info.value.details == {
        "owner": {
            "application": instance.name,
            "database": str(database.resolve()),
            "pid": os.getpid(),
            "profile": "dev-checkout-0123456789",
            "role": "runtime",
            "runtime_home": str(other_home),
        }
    }
    assert "dev-checkout-0123456789" in str(exc_info.value)
    assert _sha256(database) == before


def test_upgrade_holds_the_database_lock_while_it_migrates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, database = _instance(tmp_path, upgrade=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")
    observed: list[dict[str, Any] | None] = []
    original = candidate_application_upgrade._integrity_check

    def integrity_check(path: Path) -> None:
        observed.append(database_owner(database))
        original(path)

    monkeypatch.setattr(candidate_application_upgrade, "_integrity_check", integrity_check)
    candidate_application_upgrade.upgrade_application_database(instance)

    assert len(observed) == 1
    assert observed[0] is not None
    assert observed[0]["pid"] == os.getpid()
    assert observed[0]["application"] == instance.name
    assert observed[0]["role"] == "migration"
    assert database_owner(database) is None


def test_upgrade_refuses_while_another_process_owns_the_runtime_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.runtime.application_service.coordination import RuntimeLifecycleBusy

    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    @contextmanager
    def busy(app_name: str, *, timeout_seconds: float) -> Iterator[Any]:
        raise RuntimeLifecycleBusy("Could not coordinate application runtime lifecycle.")
        yield

    monkeypatch.setattr(candidate_application_upgrade, "candidate_runtime_upgrade", busy)

    with pytest.raises(MigrationError) as raised:
        candidate_application_upgrade.upgrade_application_database(instance)

    assert raised.value.code == "migration_runtime_active"
    assert _sha256(database) == before


@pytest.mark.parametrize("stop_timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_unsafe_stop_timeout_is_refused_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_timeout: float
) -> None:
    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with pytest.raises(MigrationError) as raised:
        candidate_application_upgrade.upgrade_application_database(
            instance, stop_timeout=stop_timeout
        )

    assert raised.value.code == "migration_stop_timeout_invalid"
    assert _sha256(database) == before


def test_upgrade_proceeds_after_application_runtime_lock_is_released(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    instance, database = _instance(tmp_path, upgrade=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    home = runtime_paths.runtime_home(instance.name)
    owner = ServiceLock(runtime_paths.service_lock_file(home))
    assert owner.acquire() is True
    owner.release()

    receipt = candidate_application_upgrade.upgrade_application_database(instance)

    assert receipt["outcome"] == "applied"
    assert receipt["stop"]["outcome"] == "absent"
    assert database.is_file()


def test_runtime_fence_rejects_hardlinked_lock_without_touching_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    home = runtime_paths.runtime_home(instance.name)
    home.mkdir(mode=0o700, parents=True)
    runtime_paths.service_lock_file(home).hardlink_to(database)

    with pytest.raises(MigrationError) as exc_info:
        candidate_application_upgrade.upgrade_application_database(instance)

    assert exc_info.value.code == "migration_runtime_lock_invalid"
    cause = exc_info.value.__cause__
    assert cause is not None and str(cause)
    assert str(cause) in str(exc_info.value)
    assert _sha256(database) == before


def test_runtime_fence_releases_lock_on_context_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, _database = _instance(tmp_path, upgrade=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with application_runtime_fence(instance.name):
        pass

    home = runtime_paths.runtime_home(instance.name)
    probe = ServiceLock(runtime_paths.service_lock_file(home))
    assert probe.acquire() is True
    probe.release()


def test_maintenance_lease_failure_prevents_database_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with maintenance_lease(instance.name, timeout_seconds=0.1):
        with pytest.raises(MigrationError) as exc_info:
            candidate_application_upgrade.upgrade_application_database(instance, lock_timeout=0.1)

    assert exc_info.value.code == "migration_maintenance_active"
    assert _sha256(database) == before


def test_consumer_maintenance_lease_spans_migration_and_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    instance, database = _instance(tmp_path, upgrade=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with maintenance_lease(instance.name, timeout_seconds=10.0) as lease:
        receipt = candidate_application_upgrade.upgrade_application_database(
            instance,
            lock_timeout=0.1,
            maintenance_lease=lease,
        )

    assert database.is_file()
    assert receipt["operation"] == "upgrade"
    assert receipt["outcome"] == "applied"
    assert receipt["backup"] is None
    assert receipt["database_identity"]
    assert receipt["after"]["current"] is True


def test_second_upgrade_is_noop_and_makes_no_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    instance, database = _instance(tmp_path)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    receipt = candidate_application_upgrade.upgrade_application_database(instance)

    assert receipt["outcome"] == "noop"
    assert receipt["changed"] is False
    assert receipt["backup"] is None
    assert not database.with_name(f"{database.name}.backups").exists()


def test_candidate_application_upgrade_binds_migration_to_runtime_attestation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, _database = _instance(tmp_path, upgrade=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")
    migrations: list[dict[str, Any]] = []
    real_upgrade = candidate_application_upgrade.upgrade_application_database

    def recording_upgrade(instance: Any, **kwargs: Any) -> dict[str, Any]:
        receipt = real_upgrade(instance, **kwargs)
        migrations.append(receipt)
        return receipt

    @contextmanager
    def runtime_upgrade(app_name: str, *, timeout_seconds: float) -> Iterator[Any]:
        with maintenance_lease(app_name, timeout_seconds=timeout_seconds) as lease:
            yield SimpleNamespace(
                maintenance_lease=lease,
                stop_receipt={
                    "outcome": "absent",
                    "status": "stopped",
                },
            )

    class RuntimeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def ensure_running(self) -> dict[str, Any]:
            return _ready_readiness(migrations[-1])

    monkeypatch.setattr(
        candidate_application_upgrade, "upgrade_application_database", recording_upgrade
    )
    monkeypatch.setattr(candidate_application_upgrade, "candidate_runtime_upgrade", runtime_upgrade)
    monkeypatch.setattr(candidate_application_upgrade, "ApplicationRuntimeClient", RuntimeClient)

    receipt = upgrade_candidate_application(instance, timeout_seconds=30.0)

    migration = migrations[-1]
    assert receipt["status"] == "ready"
    assert receipt["migration"]["database_identity"] == migration["database_identity"]
    assert receipt["readiness"]["schema_attestation"]["verified"] is True
    assert (
        receipt["readiness"]["schema_attestation"]["database_identity"]
        == (migration["database_identity"])
    )


def test_failed_candidate_runtime_replacement_leaves_database_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    def fail_stop(_app_name: str, **_kwargs: object) -> dict[str, object]:
        raise ApplicationRuntimeControlError(
            "application_runtime_active_unreachable",
            "old runtime endpoint is unreachable",
            status="active_unreachable",
        )

    monkeypatch.setattr(runtime_upgrade, "_stop_application_runtime_coordinated", fail_stop)

    with pytest.raises(
        ApplicationRuntimeControlError,
        match="old runtime endpoint is unreachable",
    ):
        with candidate_runtime_upgrade(instance.name, timeout_seconds=1.0):
            pytest.fail("failed replacement must not enter the migration window")

    assert _sha256(database) == before


def test_isolated_candidate_upgrade_uses_real_runtime_lifecycle_without_account_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance, database = _instance(tmp_path, upgrade=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")
    account_runtime = runtime_paths.runtime_home(instance.name)
    account_runtime.mkdir(mode=0o700, parents=True)
    installed = ServiceLock(runtime_paths.service_lock_file(account_runtime))
    assert installed.acquire() is True
    migrations: list[dict[str, Any]] = []
    real_upgrade = candidate_application_upgrade.upgrade_application_database

    def recording_upgrade(instance: Any, **kwargs: Any) -> dict[str, Any]:
        receipt = real_upgrade(instance, **kwargs)
        migrations.append(receipt)
        return receipt

    class StartedRuntime:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def ensure_running(self) -> dict[str, Any]:
            return _ready_readiness(migrations[-1])

    # The fixture is not an installed application, so only the candidate start is
    # replaced; stop, fence, and the maintenance lease are the real ones.
    monkeypatch.setattr(
        candidate_application_upgrade, "upgrade_application_database", recording_upgrade
    )
    monkeypatch.setattr(candidate_application_upgrade, "ApplicationRuntimeClient", StartedRuntime)
    try:
        with maintenance_lease(instance.name, timeout_seconds=10.0):
            with isolated_application_runtime() as root:
                receipt = upgrade_candidate_application(instance, timeout_seconds=30.0)
                isolated_runtime = runtime_paths.runtime_home(instance.name)
    finally:
        installed.release()

    assert receipt["status"] == "ready"
    assert receipt["stop"]["outcome"] == "absent"
    assert isolated_runtime.parent == root / "application-runtimes"
    assert receipt["migration"]["outcome"] == "applied"


def _bootstrap_instance(tmp_path: Path, *, revisions: bool = True) -> tuple[SimpleNamespace, Path]:
    database = tmp_path / "project" / "state.db"
    instance = application_instance(
        tmp_path / "project",
        database,
        revisions=revisions,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )
    return instance, database


def test_reset_refuses_a_verify_mode_application(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance, database = _instance(tmp_path)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")
    before = _sha256(database)

    with pytest.raises(MigrationError) as raised:
        candidate_application_upgrade.reset_development_database(instance)

    assert raised.value.code == "migration_reset_refused"
    assert _sha256(database) == before


def test_reset_refuses_while_the_runtime_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance, database = _bootstrap_instance(tmp_path)
    upgrade_instance(instance)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")
    home = runtime_paths.runtime_home(instance.name)
    owner = ServiceLock(runtime_paths.service_lock_file(home))
    assert owner.acquire() is True
    try:
        before = _sha256(database)
        with pytest.raises(MigrationError) as raised:
            candidate_application_upgrade.reset_development_database(instance)
        assert raised.value.code == "migration_runtime_active"
        assert _sha256(database) == before
    finally:
        owner.release()


def test_reset_deletes_the_database_and_its_wal_and_shm_files_then_prepares_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from contextlib import closing

    instance, database = _bootstrap_instance(tmp_path)
    upgrade_instance(instance)
    wal, shm = (database.with_name(database.name + suffix) for suffix in ("-wal", "-shm"))
    wal.write_bytes(b"")
    shm.write_bytes(b"")
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("INSERT INTO notes (id, title) VALUES (1, 'gone')")
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    receipt = candidate_application_upgrade.reset_development_database(instance)

    assert receipt["operation"] == "reset"
    assert set(receipt["deleted"]) == {str(database), str(wal), str(shm)}
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT count(*) FROM notes").fetchone() == (0,)
        versions = {row[0] for row in connection.execute("SELECT version_num FROM alembic_version")}
    assert {"n0001", "jobs_0002", "mesh_0006", "hotswap_0001"} == versions


def test_upgrade_of_a_project_without_revisions_creates_only_the_framework_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from contextlib import closing

    instance, database = _bootstrap_instance(tmp_path, revisions=False)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    receipt = candidate_application_upgrade.upgrade_application_database(instance)

    assert receipt["after"]["current"] is True
    with closing(sqlite3.connect(database)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
    assert "notes" not in tables
    assert {"_stackemic_jobs", "alembic_version"} <= tables


@pytest.mark.parametrize("operation", ["upgrade", "reset"])
def test_in_memory_database_is_refused_by_the_operator_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from sqlalchemy import create_engine

    instance, _database = _bootstrap_instance(tmp_path)
    instance.database_url = "sqlite://"
    instance.database_runtime.engine = create_engine("sqlite://")
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with pytest.raises(MigrationError) as raised:
        if operation == "upgrade":
            candidate_application_upgrade.upgrade_application_database(instance)
        else:
            candidate_application_upgrade.reset_development_database(instance)

    assert raised.value.code == "migration_database_not_file"


@pytest.mark.parametrize("lock_timeout", [float("nan"), float("inf"), -1.0])
def test_unsafe_lock_timeout_is_refused_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_timeout: float
) -> None:
    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with pytest.raises(MigrationError) as raised:
        candidate_application_upgrade.upgrade_application_database(
            instance, lock_timeout=lock_timeout
        )

    assert raised.value.code == "migration_lock_timeout_invalid"
    assert _sha256(database) == before
    assert not (database.parent / f"{database.name}.backups").exists()


def test_maintenance_lease_of_another_application_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance, database = _instance(tmp_path)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with maintenance_lease("another-application", timeout_seconds=10.0) as lease:
        with pytest.raises(MigrationError) as raised:
            candidate_application_upgrade.upgrade_application_database(
                instance, lock_timeout=0.1, maintenance_lease=lease
            )

    assert raised.value.code == "migration_maintenance_active"
    assert _sha256(database) == before


def _corrupt(database: Path) -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(database)) as connection:
        connection.executescript(
            "CREATE TABLE items (value INTEGER);"
            "CREATE INDEX ix_items_value ON items (value);"
            "CREATE TABLE other (value INTEGER);"
            "INSERT INTO items SELECT value FROM ("
            "WITH RECURSIVE n(value) AS (SELECT 1 UNION ALL SELECT value + 1 FROM n "
            "WHERE value < 200) SELECT value FROM n);"
            "PRAGMA writable_schema=ON;"
            "UPDATE sqlite_master SET rootpage = "
            "(SELECT rootpage FROM sqlite_master WHERE name = 'other') "
            "WHERE name = 'ix_items_value';"
        )
        connection.commit()


def test_integrity_check_refuses_a_corrupt_database(tmp_path: Path) -> None:
    database = tmp_path / "corrupt.sqlite3"
    _corrupt(database)

    with pytest.raises(MigrationError) as raised:
        candidate_application_upgrade._integrity_check(database)

    assert raised.value.code == "migration_integrity_failed"
    assert raised.value.details["result"]


def test_upgrade_refuses_a_damaged_database_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance, database = _instance(tmp_path, upgrade=False)
    _corrupt(database)
    before = _sha256(database)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    with pytest.raises(DatabaseBackupError) as raised:
        candidate_application_upgrade.upgrade_application_database(instance)

    # The backup copy fails its integrity check, so the upgrade stops before it writes.
    assert raised.value.code == "backup_integrity_failed"
    assert _sha256(database) == before


SECOND_REVISION = """\
\"\"\"note column\"\"\"

import sqlalchemy as sa
from alembic import op

revision = "n0002"
down_revision = "n0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notes", sa.Column("note", sa.Text))


def downgrade() -> None:
    pass
"""


def test_upgrade_of_a_wal_database_keeps_rows_that_are_only_in_the_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    import subprocess
    import sys
    from contextlib import closing

    instance, database = _instance(tmp_path)
    instance.database_runtime.engine.dispose()
    writer = (
        "import os, sqlite3, sys\n"
        "connection = sqlite3.connect(sys.argv[1])\n"
        "connection.execute('PRAGMA journal_mode=WAL')\n"
        "connection.execute('PRAGMA wal_autocheckpoint=0')\n"
        "connection.executemany('INSERT INTO notes (id, title) VALUES (?, ?)',"
        " [(index, f'row {index}') for index in range(1, 51)])\n"
        "connection.commit()\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", writer, str(database)], check=True)
    wal = database.with_name(database.name + "-wal")
    assert wal.is_file() and wal.stat().st_size > 0
    (tmp_path / "project" / "migrations" / "versions" / "n0002_note.py").write_text(
        SECOND_REVISION, encoding="utf-8"
    )
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    receipt = candidate_application_upgrade.upgrade_application_database(instance)

    assert receipt["outcome"] == "applied"
    backup = Path(receipt["backup"]["path"])
    with closing(sqlite3.connect(backup)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM notes").fetchone() == (50,)
        assert "n0001" in _recorded(connection) and "n0002" not in _recorded(connection)
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT COUNT(*), COUNT(note) FROM notes").fetchone() == (50, 0)
        assert "n0002" in _recorded(connection) and "n0001" not in _recorded(connection)


def test_upgrade_and_status_of_a_project_whose_paths_hold_special_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.databases.migrations import database_engine, migration_status
    from stackemic.runtime.services.schema_management.target import migration_target

    # `?` is left out: an SQLAlchemy URL reads it as the start of the query string.
    root = tmp_path / "a dir % #1 'x'"
    database = root / "data #%20.db"
    instance = application_instance(root, database, revisions=True)
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")

    receipt = candidate_application_upgrade.upgrade_application_database(instance)

    assert receipt["outcome"] == "applied"
    assert receipt["database"] == str(database.resolve())
    assert sorted(path.name for path in root.iterdir() if path.is_file()) == [database.name]
    engine = database_engine(database)
    try:
        with engine.connect() as connection:
            status = migration_status(migration_target(instance), connection)
    finally:
        engine.dispose()
    assert status.is_current is True
    assert "n0001" in status.recorded
