from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from sqlite_recovery import RecoveryError, export_backup


def _write_success_timestamp(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(f"{int(time.time())}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Export a verified SQLite backup.")
    parser.add_argument(
        "--database",
        default=os.environ.get("STACKEMIC_PRODUCTION_BASELINE_DATABASE"),
        required="STACKEMIC_PRODUCTION_BASELINE_DATABASE" not in os.environ,
    )
    parser.add_argument(
        "--success-timestamp",
        type=Path,
        default=(
            Path(os.environ["STACKEMIC_BACKUP_SUCCESS_TIMESTAMP"])
            if "STACKEMIC_BACKUP_SUCCESS_TIMESTAMP" in os.environ
            else None
        ),
    )
    parser.add_argument(
        "--backup-directory",
        default=os.environ.get("STACKEMIC_PRODUCTION_BASELINE_BACKUP_DIRECTORY"),
        required="STACKEMIC_PRODUCTION_BASELINE_BACKUP_DIRECTORY" not in os.environ,
    )
    args = parser.parse_args()
    try:
        receipt = export_backup(Path(args.database), Path(args.backup_directory))
    except RecoveryError as exc:
        print(json.dumps({"code": exc.code, "message": str(exc)}), file=sys.stderr)
        return 2
    if args.success_timestamp is not None:
        _write_success_timestamp(args.success_timestamp)
    print(json.dumps(receipt, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
