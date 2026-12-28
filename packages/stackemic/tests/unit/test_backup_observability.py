from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from deploy.backup_metrics import backup_is_fresh, render_metrics
from deploy.sqlite_recovery import export_backup

ROOT = Path(__file__).resolve().parents[4]


def test_backup_metrics_report_verified_local_and_offhost_age(tmp_path: Path) -> None:
    (tmp_path / "local.timestamp").write_text("100\n", encoding="utf-8")
    (tmp_path / "offhost.timestamp").write_text("95\n", encoding="utf-8")

    metrics = render_metrics(tmp_path, now=110)

    assert 'stackemic_backup_last_verified_timestamp_seconds{location="local"} 100' in metrics
    assert 'stackemic_backup_age_seconds{location="local"} 10' in metrics
    assert 'stackemic_backup_last_verified_timestamp_seconds{location="offhost"} 95' in metrics
    assert 'stackemic_backup_age_seconds{location="offhost"} 15' in metrics
    assert backup_is_fresh(tmp_path / "local.timestamp", now=110, max_age_seconds=13)
    assert not backup_is_fresh(tmp_path / "offhost.timestamp", now=110, max_age_seconds=13)


def test_backup_metrics_fail_closed_for_invalid_timestamp(tmp_path: Path) -> None:
    timestamp = tmp_path / "local.timestamp"
    timestamp.write_text("not-a-timestamp\n", encoding="utf-8")

    assert 'location="local"' not in render_metrics(tmp_path, now=110)
    assert not backup_is_fresh(timestamp, now=110, max_age_seconds=900)


def _create_backup(tmp_path: Path) -> tuple[Path, Path]:
    database = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE records (value TEXT NOT NULL)")
        connection.execute("INSERT INTO records VALUES ('verified')")
    receipt = export_backup(database, tmp_path / "backups")
    return database, Path(str(receipt["backup"]))


def test_isolated_restore_drill_records_rpo_and_rto(tmp_path: Path) -> None:
    _, backup = _create_backup(tmp_path)
    report = tmp_path / "restore-drill.json"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "deploy/restore_drill.py"),
            "--backup",
            str(backup),
            "--report",
            str(report),
            "--max-rpo-seconds",
            "900",
            "--max-rto-seconds",
            "60",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["objective_met"] is True
    assert payload["integrity"] == "ok"
    assert 0 <= payload["rpo_seconds"] < 900
    assert 0 <= payload["rto_seconds"] < 60
    assert not (tmp_path / "restored.sqlite3").exists()


def test_restore_drill_records_and_rejects_rpo_miss(tmp_path: Path) -> None:
    _, backup = _create_backup(tmp_path)
    receipt_path = Path(f"{backup}.receipt.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["created_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    report = tmp_path / "restore-drill.json"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "deploy/restore_drill.py"),
            "--backup",
            str(backup),
            "--report",
            str(report),
            "--max-rpo-seconds",
            "900",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 1
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["objective_met"] is False
    assert payload["rpo_seconds"] > 900
