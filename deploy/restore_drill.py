from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlite_recovery import RecoveryError, restore_backup


def _write_report(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, allow_nan=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run_drill(
    backup: Path,
    *,
    report_path: Path,
    max_rpo_seconds: float,
    max_rto_seconds: float,
) -> bool:
    started_at = datetime.now(timezone.utc)
    started = time.monotonic()
    report: dict[str, Any] = {
        "backup": str(backup.resolve()),
        "drill_started_at": started_at.isoformat(),
        "max_rpo_seconds": max_rpo_seconds,
        "max_rto_seconds": max_rto_seconds,
    }
    try:
        receipt = json.loads(Path(f"{backup}.receipt.json").read_text(encoding="utf-8"))
        created_at = datetime.fromisoformat(str(receipt["created_at"]))
        if created_at.tzinfo is None:
            raise ValueError("backup receipt timestamp must include timezone")
        rpo_seconds = (started_at - created_at.astimezone(timezone.utc)).total_seconds()
        if rpo_seconds < 0:
            raise ValueError("backup receipt timestamp is in the future")
        with tempfile.TemporaryDirectory(prefix="stackemic-restore-drill-") as directory:
            restored = Path(directory) / "restored.sqlite3"
            restore_receipt = restore_backup(restored, backup)
            report["integrity"] = restore_receipt["integrity"]
            report["restored_sha256"] = restore_receipt["sha256"]
        report["rpo_seconds"] = round(rpo_seconds, 6)
    except (KeyError, OSError, TypeError, ValueError, RecoveryError) as exc:
        report["error"] = str(exc)
        report["error_code"] = exc.code if isinstance(exc, RecoveryError) else "drill_invalid"
        report["integrity"] = "failed"
        report["rpo_seconds"] = None
    report["rto_seconds"] = round(time.monotonic() - started, 6)
    report["drill_completed_at"] = datetime.now(timezone.utc).isoformat()
    report["objective_met"] = (
        report["integrity"] == "ok"
        and report["rpo_seconds"] <= max_rpo_seconds
        and report["rto_seconds"] <= max_rto_seconds
    )
    _write_report(report_path, report)
    print(json.dumps(report, allow_nan=False, sort_keys=True))
    return bool(report["objective_met"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Run an isolated verified SQLite restore drill.")
    parser.add_argument("--backup", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--max-rpo-seconds", default=900.0, type=float)
    parser.add_argument("--max-rto-seconds", default=3600.0, type=float)
    args = parser.parse_args()
    return (
        0
        if run_drill(
            args.backup,
            report_path=args.report,
            max_rpo_seconds=args.max_rpo_seconds,
            max_rto_seconds=args.max_rto_seconds,
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
