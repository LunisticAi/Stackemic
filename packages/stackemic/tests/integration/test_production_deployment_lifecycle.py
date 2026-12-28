"""The deployment pre-start upgrades the production baseline database, then verify startup works."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

ROOT = Path(__file__).resolve().parents[4]
APP = "production_baseline.app:app"
PRESTART = ROOT / "deploy/prestart.py"
BACKUP = ROOT / "deploy/backup_sqlite.py"
RESTORE = ROOT / "deploy/restore_sqlite.py"
PREVIOUS_RELEASE = (
    ROOT / "packages/stackemic/tests/fixtures/deployment/production_baseline_pb_0001.sql"
)

VERIFY_STARTUP = """
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.tooling.commands.run_loader import load_stackemic_instance

instance = load_stackemic_instance("production_baseline.app:app")
try:
    initialize_managed_schema_if_needed(instance)
finally:
    instance.database_runtime.engine.dispose()
"""


def _environment(database: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": str(ROOT / "examples/production_baseline/src"),
        "STACKEMIC_PRODUCTION_BASELINE_DATABASE": str(database),
    }


def _run_prestart(database: Path) -> dict[str, object]:
    result = subprocess.run(
        [sys.executable, str(PRESTART), "--app", APP],
        cwd=ROOT,
        env=_environment(database),
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def _start_in_verify_mode(database: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", VERIFY_STARTUP],
        cwd=ROOT,
        env=_environment(database),
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def _application_revisions(receipt: dict[str, object]) -> list[str]:
    after = receipt["after"]
    assert isinstance(after, dict)
    return sorted(
        str(item)
        for item in after["recorded"]
        if item not in {"hotswap_0001", "jobs_0002", "mesh_0006"}
    )


def test_prestart_cold_install_applies_every_revision_then_verifies(tmp_path: Path) -> None:
    database = tmp_path / "production.sqlite3"

    receipt = _run_prestart(database)

    assert receipt["operation"] == "upgrade"
    assert receipt["outcome"] == "applied"
    assert receipt["backup"] is None
    assert _application_revisions(receipt) == ["pb_0003"]
    with closing(sqlite3.connect(database)) as connection, connection:
        assert ("pb_0003",) in connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall()
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(items)").fetchall()}
        assert {"created_at", "updated_at"} <= columns.keys()
        assert columns["created_at"][3] == 1
        assert columns["updated_at"][3] == 1
    _start_in_verify_mode(database)
    assert _run_prestart(database)["outcome"] == "noop"


def test_prestart_upgrades_retained_previous_release_and_preserves_data(tmp_path: Path) -> None:
    database = tmp_path / "production.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript(PREVIOUS_RELEASE.read_text(encoding="utf-8"))

    receipt = _run_prestart(database)

    assert receipt["outcome"] == "applied"
    backup = receipt["backup"]
    assert isinstance(backup, dict) and Path(str(backup["path"])).is_file()
    assert _application_revisions(receipt) == ["pb_0003"]
    with closing(sqlite3.connect(database)) as connection, connection:
        assert connection.execute(
            "SELECT id, name, created_at IS NOT NULL, updated_at IS NOT NULL FROM items"
        ).fetchall() == [(1, "retained-release-item", 1, 1)]
        indexes = connection.execute("PRAGMA index_list(items)").fetchall()
        assert any(row[1] == "ix_items_name" for row in indexes)
    _start_in_verify_mode(database)


def test_operator_restore_keeps_the_database_startable(tmp_path: Path) -> None:
    database = tmp_path / "production.sqlite3"
    backup_directory = tmp_path / "backups"
    _run_prestart(database)
    original_inode = database.stat().st_ino
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "INSERT INTO items (name, created_at, updated_at) "
            "VALUES ('retained-backup-row', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
    backup_result = subprocess.run(
        [
            sys.executable,
            str(BACKUP),
            "--database",
            str(database),
            "--backup-directory",
            str(backup_directory),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    backup = json.loads(backup_result.stdout)["backup"]
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DELETE FROM items")

    subprocess.run(
        [sys.executable, str(RESTORE), "--database", str(database), "--backup", backup],
        check=True,
        capture_output=True,
        text=True,
    )
    receipt = _run_prestart(database)

    assert database.stat().st_ino == original_inode
    assert receipt["outcome"] == "noop"
    _start_in_verify_mode(database)
    with closing(sqlite3.connect(database)) as connection, connection:
        assert connection.execute("SELECT name FROM items").fetchall() == [("retained-backup-row",)]
