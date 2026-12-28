"""Black-box contract of the migration commands and of application startup, on every platform.

Every test runs the real `stackemic migrate` CLI and the real startup of an application in
subprocesses, the way a deployment does, and looks only at their output and at the database.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service.paths import runtime_home, service_lock_file
from stackemic.runtime.application_service.service import ServiceLock

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

ROOT = Path(__file__).resolve().parents[4]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CONTRACT = FIXTURES / "migration_contract"
APP = "contract_app:app"
APP_V2 = "contract_app_v2:app"
APPLICATION_NAME = "contract-app"

C0001_SQL = (
    "CREATE TABLE contract_notes (title VARCHAR(120) NOT NULL, created_at DATETIME NOT NULL, "
    "id INTEGER NOT NULL, updated_at DATETIME NOT NULL, PRIMARY KEY (id), "
    "CONSTRAINT ck_contract_notes_title CHECK (length(title) > 0))"
)


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    shutil.copytree(CONTRACT / "versions", project / "migrations" / "versions")
    for name in ("contract_app.py", "contract_app_v2.py", "start_check.py"):
        shutil.copy(CONTRACT / name, project / name)
    # The Alembic files that `stackemic migrate init` writes; the database is never created.
    initialized = subprocess.run(
        [sys.executable, "-m", "stackemic.tooling.cli", "migrate", "init", "--app", APP],
        cwd=project,
        env=_environment(project, tmp_path / "unused.sqlite3", None),
        capture_output=True,
        text=True,
        check=False,
    )
    assert initialized.returncode == 0, initialized.stderr
    return project


def _add_revision(project: Path, name: str) -> None:
    shutil.copy(CONTRACT / "extra" / name, project / "migrations" / "versions" / name)


def _environment(project: Path, database: Path, extra_env: dict[str, str] | None) -> dict[str, str]:
    return {
        **os.environ,
        "CONTRACT_PROJECT_ROOT": str(project),
        "CONTRACT_DATABASE": str(database),
        "PYTHONPATH": os.pathsep.join([str(ROOT), str(project)]),
        **(extra_env or {}),
    }


def _parse(stdout: str) -> dict[str, Any] | None:
    return json.loads(stdout) if stdout.strip() else None


def _cli(
    project: Path,
    database: Path,
    command: str,
    *args: str,
    app: str = APP,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any] | None]:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "stackemic.tooling.cli",
            "migrate",
            command,
            "--app",
            app,
            "--json",
            *args,
        ],
        cwd=project,
        env=_environment(project, database, extra_env),
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, _parse(completed.stdout)


def _start(
    project: Path, database: Path, *, app: str = APP, mode: str = "verify"
) -> tuple[int, dict[str, Any] | None]:
    completed = subprocess.run(
        [sys.executable, str(project / "start_check.py"), "--app", app],
        cwd=project,
        env=_environment(project, database, {"CONTRACT_SCHEMA_MODE": mode}),
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, _parse(completed.stdout)


def _query(database: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(database)) as connection:
        return [tuple(row) for row in connection.execute(sql).fetchall()]


def _integrity_is_ok(database: Path) -> bool:
    return _query(database, "PRAGMA integrity_check") == [("ok",)]


FRAMEWORK_HEADS = {"hotswap_0001", "jobs_0002", "mesh_0006"}


def _application_revisions(database: Path) -> list[str]:
    rows = _query(database, "SELECT version_num FROM alembic_version")
    return sorted(str(row[0]) for row in rows if row[0] not in FRAMEWORK_HEADS)


def _alembic_check(project: Path, database: Path) -> int:
    """alembic check, from the project directory, with the alembic command alone."""

    return subprocess.run(
        [sys.executable, "-m", "alembic", "check"],
        cwd=project,
        env=_environment(project, database, None),
        capture_output=True,
        text=True,
        check=False,
    ).returncode


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return _project(tmp_path)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return tmp_path / "app.sqlite3"


def test_fresh_database(project: Path, database: Path) -> None:
    code, receipt = _cli(project, database, "upgrade")
    assert code == 0 and receipt is not None
    assert (receipt["outcome"], receipt["backup"]) == ("applied", None)
    assert receipt["after"]["current"] is True

    assert _start(project, database) == (0, {"ok": True})
    assert _alembic_check(project, database) == 0


def test_database_of_an_earlier_release_upgrades_with_one_command(
    project: Path, database: Path
) -> None:
    assert _cli(project, database, "upgrade")[0] == 0
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "INSERT INTO contract_notes (id, title, created_at, updated_at) "
            "VALUES (1, 'kept', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        )
        # The layout of a release before the one version table.
        connection.execute(
            "CREATE TABLE _stackemic_framework_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        connection.execute(
            "INSERT INTO _stackemic_framework_version SELECT version_num FROM alembic_version "
            "WHERE version_num IN ('hotswap_0001', 'jobs_0002', 'mesh_0006')"
        )
        connection.execute("INSERT INTO _stackemic_framework_version VALUES ('core_0001')")
        connection.execute(
            "DELETE FROM alembic_version WHERE version_num IN ('hotswap_0001', 'jobs_0002', 'mesh_0006')"
        )
    notes = _query(database, "SELECT * FROM contract_notes")

    code, refused = _start(project, database)
    assert code == 2 and refused is not None
    assert refused["code"] == "schema_not_ready"
    assert "_stackemic_framework_version" in refused["message"]
    assert "stackemic migrate upgrade --app" in refused["message"]

    code, receipt = _cli(project, database, "upgrade")
    assert code == 0 and receipt is not None
    assert receipt["outcome"] == "applied"
    assert receipt["moved"]["revisions"] == ["hotswap_0001", "jobs_0002", "mesh_0006"]
    assert receipt["moved"]["retired"] == ["core_0001"]
    assert receipt["moved"]["tables"] == ["_stackemic_framework_version"]
    backup = Path(receipt["backup"]["path"])
    assert ("_stackemic_framework_version",) in _query(
        backup, "SELECT name FROM sqlite_master WHERE type = 'table'"
    )
    assert set(receipt["after"]["recorded"]) == {"c0001", *FRAMEWORK_HEADS}
    assert ("_stackemic_framework_version",) not in _query(
        database, "SELECT name FROM sqlite_master WHERE type = 'table'"
    )
    assert _query(database, "SELECT * FROM contract_notes") == notes
    assert _integrity_is_ok(database)
    assert _start(project, database) == (0, {"ok": True})
    assert _alembic_check(project, database) == 0

    code, again = _cli(project, database, "upgrade")
    assert code == 0 and again is not None
    assert again["outcome"] == "noop"
    assert again["moved"]["statements"] == []


def test_application_upgrade(project: Path, database: Path) -> None:
    assert _cli(project, database, "upgrade")[0] == 0
    _add_revision(project, "c0002_priority.py")

    code, refused = _start(project, database, app=APP_V2)
    assert code == 2 and refused is not None
    assert refused["code"] == "schema_not_ready"
    assert "stackemic migrate upgrade --app" in refused["message"]

    code, receipt = _cli(project, database, "upgrade", app=APP_V2)
    assert code == 0 and receipt is not None
    assert receipt["outcome"] == "applied"
    assert Path(receipt["backup"]["path"]).is_file()

    assert _start(project, database, app=APP_V2) == (0, {"ok": True})


def test_equivalent_model_spellings(project: Path, database: Path) -> None:
    assert _cli(project, database, "upgrade")[0] == 0

    assert _start(project, database) == (0, {"ok": True})
    assert _alembic_check(project, database) == 0
    columns = [row[1] for row in _query(database, "PRAGMA table_info(contract_notes)")]
    assert columns == ["title", "created_at", "id", "updated_at"]


def test_copied_and_moved_database(tmp_path: Path, project: Path, database: Path) -> None:
    assert _cli(project, database, "upgrade")[0] == 0

    moved_project = tmp_path / "moved" / "project"
    shutil.copytree(project, moved_project)
    moved_database = tmp_path / "moved" / "copy.sqlite3"
    shutil.copyfile(database, moved_database)

    assert _start(moved_project, moved_database) == (0, {"ok": True})
    _add_revision(moved_project, "c0002_priority.py")
    code, receipt = _cli(moved_project, moved_database, "upgrade")
    assert code == 0 and receipt is not None and receipt["outcome"] == "applied"
    assert "priority" in [
        row[1] for row in _query(moved_database, "PRAGMA table_info(contract_notes)")
    ]


def test_restored_backup(project: Path, database: Path) -> None:
    assert _cli(project, database, "upgrade")[0] == 0
    _add_revision(project, "c0002_priority.py")
    code, receipt = _cli(project, database, "upgrade")
    assert code == 0 and receipt is not None

    shutil.copyfile(receipt["backup"]["path"], database)
    assert _application_revisions(database) == ["c0001"]

    code, restored = _cli(project, database, "upgrade")
    assert code == 0 and restored is not None
    assert "c0002" in restored["after"]["recorded"]


def test_crash_during_upgrade(project: Path, database: Path) -> None:
    assert _cli(project, database, "upgrade")[0] == 0
    _add_revision(project, "c0002_priority.py")
    _add_revision(project, "c0003_crash.py")

    code, output = _cli(project, database, "upgrade", extra_env={"CONTRACT_CRASH": "1"})

    assert code == 17 and output is None
    assert _application_revisions(database) == ["c0001"]
    assert _integrity_is_ok(database)
    backups = list((database.parent / f"{database.name}.backups").glob("*.sqlite3"))
    assert backups
    code, receipt = _cli(project, database, "upgrade")
    assert code == 0 and receipt is not None
    assert _application_revisions(database) == ["c0003"]


def test_concurrent_upgrades(project: Path, database: Path) -> None:
    command = [
        sys.executable,
        "-m",
        "stackemic.tooling.cli",
        "migrate",
        "upgrade",
        "--app",
        APP,
        "--json",
    ]
    environment = _environment(project, database, None)
    processes = [
        subprocess.Popen(
            command,
            cwd=project,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    results = []
    for process in processes:
        stdout, _ = process.communicate(timeout=120)
        results.append((process.returncode, _parse(stdout)))

    assert any(code == 0 for code, _ in results), results
    for code, payload in results:
        assert payload is not None
        if code == 0:
            assert payload["outcome"] in {"applied", "noop"}
        else:
            assert (code, payload["code"]) == (2, "migration_maintenance_active")
    assert _integrity_is_ok(database)
    assert _start(project, database) == (0, {"ok": True})


def test_upgrade_refuses_while_the_application_runs(project: Path, database: Path) -> None:
    lock = ServiceLock(service_lock_file(runtime_home(APPLICATION_NAME)))
    assert lock.acquire()
    try:
        code, failure = _cli(project, database, "upgrade")
    finally:
        lock.release()

    assert code == 2 and failure is not None
    assert failure["code"] == "migration_runtime_active"
    assert not database.exists()


def test_bootstrap_development_flow(project: Path, database: Path) -> None:
    assert _start(project, database, mode="bootstrap") == (0, {"ok": True})
    assert _application_revisions(database) == ["c0001"]
    before = database.read_bytes()

    assert _start(project, database, mode="bootstrap") == (0, {"ok": True})

    assert database.read_bytes() == before
