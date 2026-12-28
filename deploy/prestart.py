from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from typing import Any

from stackemic.databases.migrations import MigrationError
from stackemic.tooling.commands.run_loader import load_stackemic_instance
from stackemic.tooling.migrations import upgrade_application_database


def _emit(payload: Mapping[str, Any], *, stream: Any = None) -> None:
    print(
        json.dumps(dict(payload), allow_nan=False, sort_keys=True),
        file=stream or sys.stdout,
        flush=True,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the production schema pre-start upgrade.")
    parser.add_argument("--app", default="production_baseline.app:app")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        _emit(upgrade_application_database(load_stackemic_instance(args.app)))
    except MigrationError as exc:
        _emit(
            {"operation": "upgrade", "outcome": "failed", **exc.to_dict()},
            stream=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
