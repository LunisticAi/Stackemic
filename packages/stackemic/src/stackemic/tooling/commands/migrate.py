"""Thin CLI over Alembic: init writes the Alembic files; upgrade and reset wrap alembic upgrade heads.

upgrade and reset stop a running runtime of the application under the maintenance lease first,
and leave it stopped: the next client call starts it on the new heads, unless the application is
disabled. upgrade prints the SQL that
moved the version tables of earlier releases into alembic_version.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping

from stackemic.databases.backups import DatabaseBackupError
from stackemic.databases.migrations import MigrationError
from stackemic.runtime.application_service.disabled import (
    DisabledRuntime,
    read_disabled_runtime,
)
from stackemic.runtime.application_service.paths import runtime_profile
from stackemic.runtime.services.schema_management.messages import (
    INITIAL_REVISION_COMMAND,
    UPGRADE_COMMAND,
)
from stackemic.runtime.services.schema_management.project_files import write_project_files
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.migrations.upgrade import (
    reset_development_database,
    upgrade_application_database,
)

from .run_loader import load_stackemic_instance


def _emit(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, allow_nan=False, indent=2, sort_keys=True))


def _recorded(receipt: Mapping[str, Any]) -> str:
    return ", ".join(receipt["after"]["recorded"])


_SKIPPED = {
    "bootstrap": "its start upgrades its own database",
    "in_memory": "its database is in memory",
}


def _label(entry: Mapping[str, Any]) -> str:
    mount_path = entry["mount_path"]
    return f"{entry['application']} ({mount_path})" if mount_path else str(entry["application"])


def _print_database(entry: Mapping[str, Any]) -> None:
    backup = entry["backup"]
    if backup:
        print(f"Backup: {backup['path']}")
    elif entry["outcome"] == "noop":
        print("Backup: none (no pending revision)")
    else:
        print("Backup: none (new database)")
    _print_moved(entry)
    print(f"Database: {entry['database']} at {_recorded(entry)}")


def _disabled(receipt: Mapping[str, Any]) -> DisabledRuntime | None:
    application = str(receipt["application"])
    return read_disabled_runtime(application, runtime_profile(application))


def _emit_receipt(receipt: Mapping[str, Any]) -> None:
    disabled = _disabled(receipt)
    _emit({**receipt, "disabled": None if disabled is None else disabled.as_payload()})


def _print_stop(receipt: Mapping[str, Any]) -> None:
    disabled = _disabled(receipt)
    stop = receipt.get("stop")
    if disabled is not None:
        print(
            f"Runtime {receipt['application']} is disabled and stays stopped. "
            f"To enable it, run: {disabled.enable_command()}"
        )
    elif stop is not None and stop.get("outcome") == "stopped":
        print(f"Stopped runtime {receipt['application']}; the next client call starts it again")


def _print_moved(receipt: Mapping[str, Any]) -> None:
    moved = receipt.get("moved") or {}
    if moved.get("statements"):
        print(f"Moved the old version tables {', '.join(moved['tables'])} into alembic_version:")
        for statement in moved["statements"]:
            print(f"  {statement}")
    if moved.get("removed"):
        # Rows that are an ancestor of another recorded revision, or a retired revision.
        print(f"Removed from alembic_version: {', '.join(moved['removed'])}")
    if moved.get("retired"):
        print(f"Dropped retired revisions: {', '.join(moved['retired'])}")


def _init(args: Any) -> int:
    instance = load_stackemic_instance(args.app)
    target = migration_target(instance)
    for path in write_project_files(Path(instance.project_root), args.app, target=target):
        print(f"Wrote {path}")
    # Alembic writes a revision only for a database that has every earlier revision.
    print(f"First: {UPGRADE_COMMAND}")
    print(f"Next: {INITIAL_REVISION_COMMAND}")
    print(f"Then: {UPGRADE_COMMAND}")
    return 0


def _upgrade(args: Any) -> int:
    instance = load_stackemic_instance(args.app)
    if not args.json:
        print(f"Running: {UPGRADE_COMMAND}")
    receipt = upgrade_application_database(
        instance,
        lock_timeout=args.lock_timeout,
        stop_timeout=args.stop_timeout,
        backup_directory=args.backup_directory,
    )
    if args.json:
        _emit_receipt(receipt)
        return 0
    _print_stop(receipt)
    entries = receipt["databases"]
    if len(entries) == 1:
        _print_database(entries[0])
        return 0
    for entry in entries:
        if entry["outcome"] == "skipped":
            print(f"Application {_label(entry)}: skipped, {_SKIPPED[entry['reason']]}")
            continue
        print(f"Application {_label(entry)}: {entry['outcome']}")
        _print_database(entry)
    return 0


def _reset(args: Any) -> int:
    instance = load_stackemic_instance(args.app)
    target = migration_target(instance)
    if not args.yes:
        print(f"Add --yes to delete {target.database}", file=sys.stderr)
        return 2
    receipt = reset_development_database(
        instance, lock_timeout=args.lock_timeout, stop_timeout=args.stop_timeout
    )
    if args.json:
        _emit_receipt(receipt)
        return 0
    _print_stop(receipt)
    for path in receipt["deleted"]:
        print(f"Deleted {path}")
    print(f"Running: {UPGRADE_COMMAND}")
    print(f"Database: {receipt['database']} at {_recorded(receipt)}")
    for entry in receipt["preserved"]:
        print(f"Not reset: application {_label(entry)}, {entry['database'] or 'in memory'}")
    return 0


_HANDLERS = {"init": _init, "upgrade": _upgrade, "reset": _reset}


def _fail(args: Any, operation: str, payload: Mapping[str, Any]) -> int:
    if getattr(args, "json", False):
        _emit({"operation": operation, "outcome": "failed", **payload})
    else:
        print(f"error[{payload['code']}]: {payload['message']}", file=sys.stderr)
        receipt = payload.get("details", {}).get("receipt", {})
        for entry in receipt.get("databases", ()):
            backup = entry["backup"]
            copy = f"backup {backup['path']}" if backup else "no backup"
            print(
                f"  {_label(entry)}: {entry['outcome']}, {entry['database']}, {copy}",
                file=sys.stderr,
            )
    return 2


def handle_migrate(args: Any) -> int:
    operation = str(args.migrate_cmd)
    try:
        return _HANDLERS[operation](args)
    except MigrationError as exc:
        return _fail(args, operation, exc.to_dict())
    except DatabaseBackupError as exc:
        return _fail(args, operation, {"code": exc.code, "details": {}, "message": exc.message})
    except Exception as exc:
        return _fail(
            args, operation, {"code": "migration_internal_error", "message": type(exc).__name__}
        )


__all__ = ["handle_migrate"]
