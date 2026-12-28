from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from sqlite_recovery import RecoveryError, restore_backup


def main() -> int:
    parser = argparse.ArgumentParser(description="Restore a verified SQLite backup.")
    parser.add_argument(
        "--database",
        default=os.environ.get("STACKEMIC_PRODUCTION_BASELINE_DATABASE"),
        required="STACKEMIC_PRODUCTION_BASELINE_DATABASE" not in os.environ,
    )
    parser.add_argument("--backup", required=True)
    args = parser.parse_args()
    try:
        receipt = restore_backup(Path(args.database), Path(args.backup))
    except RecoveryError as exc:
        print(json.dumps({"code": exc.code, "message": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(receipt, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
