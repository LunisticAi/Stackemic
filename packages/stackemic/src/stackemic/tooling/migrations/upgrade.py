"""Application database upgrade and single-process candidate activation."""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from alembic.util.exc import CommandError
from sqlalchemy.exc import SQLAlchemyError

from stackemic.databases.backups import DatabaseBackup, create_backup, default_backup_directory
from stackemic.databases.migrations import (
    MigrationError,
    MigrationTarget,
    UpgradeResult,
    alembic_failure,
    database_engine,
    migration_connection,
    migration_status,
    old_version_tables,
    prepare_database,
    script_revisions,
    upgrade_database,
)
from stackemic.databases.schema_identity import opaque_database_identity
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeControlError,
    candidate_runtime_upgrade,
    stop_application_runtime,
)
from stackemic.runtime.application_service.coordination import RuntimeLifecycleBusy
from stackemic.runtime.application_service.disabled import (
    APPLICATION_RUNTIME_DISABLED,
    read_disabled_runtime,
)
from stackemic.runtime.application_service.maintenance import (
    MaintenanceLease,
    MaintenanceLeaseError,
)
from stackemic.runtime.application_service.paths import runtime_profile
from stackemic.runtime.services.schema_management.config import resolve_schema_management_config
from stackemic.runtime.services.schema_management.target import (
    ApplicationDatabase,
    migration_target,
    process_databases,
)

from .runtime_fence import application_runtime_fence

DEFAULT_STOP_TIMEOUT_SECONDS = 30.0


class CandidateApplicationUpgradeError(RuntimeError):
    """Raised when candidate upgrade evidence is incomplete or inconsistent."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        receipt: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.receipt = dict(receipt or {})


def _remaining(deadline: float, receipt: Mapping[str, Any]) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise CandidateApplicationUpgradeError(
            "candidate_application_upgrade_timeout",
            "Candidate application upgrade reached its deadline.",
            receipt=receipt,
        )
    return remaining


def _require_evidence(
    *,
    actual: Mapping[str, Any],
    expected: Mapping[str, Any],
    code: str,
    message: str,
    receipt: Mapping[str, Any],
) -> None:
    if any(
        value is None or key not in actual or actual[key] != value
        for key, value in expected.items()
    ):
        raise CandidateApplicationUpgradeError(code, message, receipt=receipt)


def _require_fields(
    *,
    actual: Mapping[str, Any],
    fields: tuple[str, ...],
    code: str,
    message: str,
    receipt: Mapping[str, Any],
) -> None:
    if any(
        key not in actual
        or not isinstance(actual[key], str)
        or not actual[key]
        or actual[key] != actual[key].strip()
        for key in fields
    ):
        raise CandidateApplicationUpgradeError(code, message, receipt=receipt)


def _safe_readiness(readiness: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: readiness[key]
        for key in (
            "artifact_identity",
            "runtime_fingerprint",
            "runtime_id",
            "schema_attestation",
            "status",
        )
        if key in readiness
    }


def _require_stop_receipt(receipt: Mapping[str, Any], upgrade_receipt: Mapping[str, Any]) -> None:
    if receipt.get("outcome") == "absent" and receipt.get("status") == "stopped":
        return
    evidence = receipt.get("evidence")
    if (
        receipt.get("outcome") != "stopped"
        or receipt.get("status") != "stopped"
        or not isinstance(evidence, Mapping)
        or evidence.get("process_exited") is not True
        or evidence.get("endpoint_available") is not False
        or evidence.get("lock_held") is not False
    ):
        raise CandidateApplicationUpgradeError(
            "candidate_application_upgrade_stop_receipt_invalid",
            "Runtime stop receipt does not prove process exit and released endpoint and lock.",
            receipt=upgrade_receipt,
        )


def _stop_failed_candidate(
    app_name: str,
    *,
    timeout_seconds: float,
    client: ApplicationRuntimeClient | None,
    expected_runtime_id: str | None,
) -> dict[str, Any]:
    if expected_runtime_id is None:
        return {
            "outcome": "skipped",
            "reason": "runtime_id_unavailable",
            "status": "unknown",
        }
    if timeout_seconds <= 0:
        return {
            "outcome": "skipped",
            "reason": "deadline_exhausted",
            "status": "unknown",
        }
    try:
        return dict(
            stop_application_runtime(
                app_name,
                timeout_seconds=min(5.0, timeout_seconds),
                client=client,
                expected_runtime_id=expected_runtime_id,
            )
        )
    except Exception as exc:
        return {
            "error_type": type(exc).__name__,
            "outcome": "failed",
            "status": "unknown",
        }


def _stop_runtime_under_lease(
    stack: ExitStack, application: str, *, lock_timeout: float, stop_timeout: float
) -> dict[str, Any]:
    """Take the lifecycle lock and the maintenance lease, then stop the runtime under them.

    Both stay held until the stack closes: a client that finds the runtime stopped waits for
    the lifecycle lock instead of asking the supervisor to start it, and a runtime that starts
    from any other source refuses to run while the lease is held.
    """

    try:
        upgrade = stack.enter_context(
            candidate_runtime_upgrade(application, timeout_seconds=lock_timeout + stop_timeout)
        )
    except MaintenanceLeaseError as exc:
        raise MigrationError(
            "migration_maintenance_active",
            f"Application maintenance lease for '{application}' is active.",
        ) from exc
    except ApplicationRuntimeControlError as exc:
        raise MigrationError(
            "migration_runtime_active",
            f"Application runtime '{application}' is active and could not be stopped: {exc}",
            details={"runtime_code": exc.code},
        ) from exc
    except RuntimeLifecycleBusy as exc:
        raise MigrationError(
            "migration_runtime_active",
            f"Application runtime '{application}' is starting or stopping in another process: {exc}",
        ) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise MigrationError(
            "migration_runtime_lock_invalid",
            f"Application runtime lock for '{application}' could not be proven safe: {exc}",
            details={"cause": type(exc).__name__},
        ) from exc
    return dict(upgrade.stop_receipt)


def _retain_maintenance_lease(stack: ExitStack, application: str, lease: MaintenanceLease) -> None:
    if lease.app_name != application:
        raise MigrationError(
            "migration_maintenance_active",
            "Migration requires an active maintenance lease for the same application.",
        )
    try:
        stack.enter_context(lease.retain())
    except MaintenanceLeaseError as exc:
        raise MigrationError(
            "migration_maintenance_active",
            "Migration requires an active maintenance lease for the same application.",
        ) from exc


@contextmanager
def _exclusive_application(
    instance: Any,
    databases: Iterable[Path],
    lock_timeout: float,
    maintenance_lease: MaintenanceLease | None = None,
    *,
    stop_timeout: float = DEFAULT_STOP_TIMEOUT_SECONDS,
) -> Iterator[dict[str, Any] | None]:
    """Hold the maintenance lease and the runtime fence of the application and its databases.

    Without a lease from the caller, this takes the lifecycle lock and the lease, stops the
    runtime under them, and yields the stop receipt. With a lease, the caller owns the stop.
    """

    if not math.isfinite(lock_timeout) or lock_timeout < 0:
        raise MigrationError(
            "migration_lock_timeout_invalid",
            "The lock timeout must be a finite number of seconds that is not negative.",
        )
    if not math.isfinite(stop_timeout) or stop_timeout <= 0:
        raise MigrationError(
            "migration_stop_timeout_invalid",
            "The stop timeout must be a finite number of seconds greater than zero.",
        )
    with ExitStack() as stack:
        stop: dict[str, Any] | None = None
        if maintenance_lease is None:
            stop = _stop_runtime_under_lease(
                stack, instance.name, lock_timeout=lock_timeout, stop_timeout=stop_timeout
            )
        else:
            _retain_maintenance_lease(stack, instance.name, maintenance_lease)
        stack.enter_context(application_runtime_fence(instance.name, databases))
        yield stop


def _integrity_check(database: Path) -> None:
    try:
        with closing(sqlite3.connect(database)) as connection:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.DatabaseError as error:
        # SQLite cannot even run the check on a file this damaged.
        rows = [(f"{type(error).__name__}: {error}",)]
    if rows != [("ok",)]:
        raise MigrationError(
            "migration_integrity_failed",
            "The database failed the SQLite integrity check after the upgrade.",
            details={"result": [str(row[0]) for row in rows]},
        )


def _require_database_file(instance: Any) -> tuple[Any, Path]:
    target = migration_target(instance)
    if target.database is None:
        raise MigrationError(
            "migration_database_not_file",
            "The application does not use a file-backed SQLite database.",
        )
    return target, target.database


def _application_fields(item: ApplicationDatabase) -> dict[str, Any]:
    return {
        "application": item.name,
        "database": None if item.file is None else str(item.file),
        "mount_path": item.mount_path,
    }


@dataclass
class _DatabaseUpgrade:
    """One database of the process: what the upgrade must do with it, then what it did."""

    item: ApplicationDatabase
    target: MigrationTarget
    skipped: str | None = None  # why the upgrade leaves this database alone
    pending: bool = False  # the upgrade changes it
    backup: DatabaseBackup | None = None
    outcome: str = "pending"  # until the upgrade of this database runs
    result: UpgradeResult | None = None

    @property
    def database(self) -> Path:
        assert self.item.file is not None
        return self.item.file

    def back_up(self, directory: Path | None) -> None:
        if not self.pending or not _holds_data(self.database):
            return
        self.backup = create_backup(
            self.database,
            # Two applications can use the same file name, so each child has its own folder.
            default_backup_directory(self.database)
            if directory is None
            else directory.joinpath(*self.item.parents),
        )

    def run(self) -> None:
        self.outcome = "failed"
        self.database.parent.mkdir(parents=True, exist_ok=True)
        engine = database_engine(self.database)
        try:
            with migration_connection(engine) as connection:
                self.result = upgrade_database(self.target, connection, app=self.item.instance)
        finally:
            engine.dispose()
        _integrity_check(self.database)
        self.outcome = "applied" if self.result.changed else "noop"

    def receipt(self) -> dict[str, Any]:
        fields = {
            **_application_fields(self.item),
            "backup": None if self.backup is None else self.backup.to_dict(),
            "database_identity": None
            if self.item.file is None
            else opaque_database_identity(backend="sqlite", target=self.item.file),
            "outcome": self.outcome,
        }
        if self.skipped is not None:
            fields["reason"] = self.skipped
        if self.result is not None:
            fields.update(self.result.to_dict())
        return fields


def _holds_data(database: Path) -> bool:
    return database.is_file() and database.stat().st_size > 0


def _plan(item: ApplicationDatabase) -> _DatabaseUpgrade:
    """Decide what one database needs; it only reads."""

    plan = _DatabaseUpgrade(item, migration_target(item.instance))
    if item.mount_path is not None:
        # The start of these children prepares their database.
        if item.file is None:
            plan.skipped = "in_memory"
        elif _starts_in_bootstrap(item.instance):
            plan.skipped = "bootstrap"
        if plan.skipped is not None:
            plan.outcome = "skipped"
            return plan
    try:
        plan.pending = _needs_upgrade(plan.target, plan.database)
    except MigrationError as exc:
        if item.mount_path is None:
            raise
        raise MigrationError(
            exc.code, f"Application '{item.name}': {exc.message}", details=exc.details
        ) from exc
    if not plan.pending:
        plan.outcome = "noop"
    return plan


def _starts_in_bootstrap(instance: Any) -> bool:
    config = resolve_schema_management_config(
        getattr(instance, "schema_management", None),
        runtime_mode=str(getattr(instance, "mode", "") or ""),
    )
    return config.mode == "bootstrap"


def _needs_upgrade(target: MigrationTarget, database: Path) -> bool:
    script_revisions(target)  # refuses a broken revision history, also for a new database
    if not _holds_data(database):
        return True
    engine = database_engine(database)
    try:
        with engine.connect() as connection:
            status = migration_status(target, connection)
            moves = old_version_tables(connection)
    except SQLAlchemyError:
        # An unreadable file: its backup reports the damage.
        return True
    finally:
        engine.dispose()
    if status.unknown and not moves:
        # Alembic would report this only after the databases before this one changed.
        raise alembic_failure(
            CommandError(f"Can't locate revision identified by '{status.unknown[0]}'")
        )
    return bool(moves) or not status.is_current


def _upgrade_failure(
    exc: Exception, failed: _DatabaseUpgrade, receipt: Mapping[str, Any]
) -> MigrationError:
    """The error of one database, with the receipt of every database of the process."""

    cause = (
        exc
        if isinstance(exc, MigrationError)
        # The text of an unknown error can hold application data.
        else MigrationError("migration_upgrade_failed", type(exc).__name__)
    )
    return MigrationError(
        cause.code,
        f"Application '{failed.item.name}': {cause.message}",
        details={**cause.details, "receipt": dict(receipt)},
    )


def upgrade_application_database(
    instance: Any,
    *,
    lock_timeout: float = 0.0,
    backup_directory: Path | None = None,
    maintenance_lease: MaintenanceLease | None = None,
    stop_timeout: float = DEFAULT_STOP_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run alembic upgrade heads on every database of one process and return a JSON receipt.

    The process of the application opens its own database and the database of each application
    that it mounts in preserve mode, at any depth. The upgrade takes the lifecycle lock and the
    maintenance lease, stops a running runtime under them, and holds the runtime fence with the
    ownership lock of every database. It then checks the revisions of every database and backs up
    each existing database that has a pending revision, before it changes one of them.

    Each database is upgraded in one transaction, a child before the application that mounts it,
    and checked with SQLite's integrity check. Databases cannot share a transaction: when one
    fails, the upgrade stops, and the error of a process with several databases holds the receipt
    under `details["receipt"]`. The runtime stays stopped; the next client call starts it on the
    new heads. A caller that passes its own maintenance lease has stopped the runtime itself.
    A project without application revisions gets only the framework tables.
    """

    _require_database_file(instance)
    databases = process_databases(instance)
    files = tuple(item.file for item in databases if item.file is not None)
    with _exclusive_application(
        instance, files, lock_timeout, maintenance_lease, stop_timeout=stop_timeout
    ) as stop:
        plans = [_plan(item) for item in databases]
        for plan in plans:
            plan.back_up(backup_directory)

        def receipt(outcome: str) -> dict[str, Any]:
            entries = [plan.receipt() for plan in plans]
            root = {key: value for key, value in entries[-1].items() if key != "mount_path"}
            return {
                **root,
                "databases": entries,
                "operation": "upgrade",
                "outcome": outcome,
                "stop": stop,
            }

        for plan in plans:
            if plan.skipped is not None:
                continue
            try:
                plan.run()
            except Exception as exc:
                if len(plans) == 1:
                    raise
                raise _upgrade_failure(exc, plan, receipt("failed")) from exc
    changed = any(plan.outcome == "applied" for plan in plans)
    return {**receipt("applied" if changed else "noop"), "changed": changed}


def reset_development_database(
    instance: Any,
    *,
    lock_timeout: float = 0.0,
    stop_timeout: float = DEFAULT_STOP_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Delete the development database of the application, then run the development start operation.

    The databases of its preserve children stay; the receipt names them under `preserved`.
    """

    config = resolve_schema_management_config(
        getattr(instance, "schema_management", None),
        runtime_mode=str(getattr(instance, "mode", "") or ""),
    )
    if config.mode != "bootstrap":
        raise MigrationError(
            "migration_reset_refused",
            "Reset deletes a development database only; this application starts in verify mode.",
        )
    target, database = _require_database_file(instance)
    companions = tuple(
        database.with_name(database.name + suffix) for suffix in ("-wal", "-shm", "-journal")
    )
    with _exclusive_application(
        instance, (database,), lock_timeout, stop_timeout=stop_timeout
    ) as stop:
        deleted: list[str] = []
        for path in (database, *companions):
            if path.exists():
                path.unlink()
                deleted.append(str(path))
        database.parent.mkdir(parents=True, exist_ok=True)
        engine = database_engine(database)
        try:
            with migration_connection(engine) as connection:
                result = prepare_database(target, connection, app=instance)
        finally:
            engine.dispose()
    return {
        "application": instance.name,
        "database": str(database),
        "deleted": deleted,
        "operation": "reset",
        "preserved": [_application_fields(item) for item in process_databases(instance)[:-1]],
        "stop": stop,
        **result.to_dict(),
    }


def upgrade_candidate_application(
    instance: Any,
    *,
    timeout_seconds: float,
    activate_candidate: Callable[[float], Mapping[str, Any] | None] | None = None,
    backup_directory: Path | None = None,
) -> dict[str, Any]:
    """Stop, migrate, activate, and start one candidate application, then compare readiness."""

    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise CandidateApplicationUpgradeError(
            "candidate_application_upgrade_timeout_invalid",
            "Candidate application upgrade timeout must be finite and positive.",
        )

    deadline = time.monotonic() + timeout_seconds
    application = str(instance.name)
    project_root = Path(instance.project_root)
    receipt: dict[str, Any] = {
        "application": application,
        "format_version": 1,
        "operation": "candidate_application_upgrade",
        "status": "pending",
    }
    disabled = read_disabled_runtime(application, runtime_profile(application))
    if disabled is not None:
        # The upgrade ends with a start that must attest the new schema: refuse before the stop.
        raise CandidateApplicationUpgradeError(
            APPLICATION_RUNTIME_DISABLED,
            disabled.message(),
            receipt={**receipt, "disabled": disabled.as_payload()},
        )

    stage = "runtime_stop"
    try:
        with candidate_runtime_upgrade(
            application,
            timeout_seconds=_remaining(deadline, receipt),
        ) as runtime_upgrade:
            receipt["stop"] = dict(runtime_upgrade.stop_receipt)
            _require_stop_receipt(receipt["stop"], receipt)
            stage = "migration"
            migration = upgrade_application_database(
                instance,
                lock_timeout=_remaining(deadline, receipt),
                backup_directory=backup_directory,
                maintenance_lease=runtime_upgrade.maintenance_lease,
            )
            receipt["migration"] = dict(migration)
            if migration.get("outcome") not in {"applied", "noop"}:
                raise CandidateApplicationUpgradeError(
                    "candidate_application_upgrade_migration_receipt_invalid",
                    "Candidate migration receipt does not report an applied or no-op outcome.",
                    receipt=receipt,
                )
            _require_fields(
                actual=migration,
                fields=("database_identity",),
                code="candidate_application_upgrade_migration_receipt_invalid",
                message="Candidate migration receipt is missing required identity evidence.",
                receipt=receipt,
            )
            backup = migration.get("backup")
            if backup is not None and (
                not isinstance(backup, Mapping)
                or not isinstance(backup.get("sha256"), str)
                or not backup["sha256"]
            ):
                raise CandidateApplicationUpgradeError(
                    "candidate_application_upgrade_backup_receipt_invalid",
                    "Candidate migration did not produce matching verified backup evidence.",
                    receipt=receipt,
                )
            stage = "activation"
            if activate_candidate is not None:
                activation = activate_candidate(_remaining(deadline, receipt))
                if activation is not None and not isinstance(activation, Mapping):
                    raise CandidateApplicationUpgradeError(
                        "candidate_application_upgrade_activation_receipt_invalid",
                        "Candidate activation must return a mapping or None.",
                        receipt=receipt,
                    )
                receipt["activation"] = dict(activation or {})
            else:
                receipt["activation"] = None
            _remaining(deadline, receipt)
    except CandidateApplicationUpgradeError:
        raise
    except Exception as exc:
        if isinstance(exc, MigrationError) and "receipt" in exc.details:
            # Some databases of the process changed before the failure.
            receipt["migration"] = dict(exc.details["receipt"])
        raise CandidateApplicationUpgradeError(
            f"candidate_application_upgrade_{stage}_failed",
            f"Candidate application upgrade failed during {stage.replace('_', ' ')}.",
            receipt=receipt,
        ) from exc

    runtime_client: ApplicationRuntimeClient | None = None
    try:
        runtime_client = ApplicationRuntimeClient(
            app_name=application,
            workspace=project_root,
            startup_timeout_seconds=_remaining(deadline, receipt),
        )
        readiness = runtime_client.ensure_running()
        receipt["readiness"] = _safe_readiness(readiness)
        _require_fields(
            actual=readiness,
            fields=("artifact_identity", "runtime_fingerprint", "runtime_id", "status"),
            code="candidate_application_upgrade_readiness_mismatch",
            message="Candidate readiness is missing required runtime identity evidence.",
            receipt=receipt,
        )
        attestation = readiness.get("schema_attestation")
        if not isinstance(attestation, Mapping):
            raise CandidateApplicationUpgradeError(
                "candidate_application_upgrade_readiness_mismatch",
                "Candidate readiness has no schema attestation.",
                receipt=receipt,
            )
        _require_evidence(
            actual=readiness,
            expected={"status": "ready"},
            code="candidate_application_upgrade_readiness_mismatch",
            message="Candidate runtime is not ready.",
            receipt=receipt,
        )
        _require_evidence(
            actual=attestation,
            expected={
                "database_identity": migration.get("database_identity"),
                "revisions": list(migration["after"]["recorded"]),
                "verified": True,
            },
            code="candidate_application_upgrade_readiness_mismatch",
            message="Candidate readiness attestation does not match migration evidence.",
            receipt=receipt,
        )
    except Exception as exc:
        receipt["cleanup"] = _stop_failed_candidate(
            application,
            timeout_seconds=max(0.0, deadline - time.monotonic()),
            client=runtime_client,
            expected_runtime_id=(
                str(receipt.get("readiness", {}).get("runtime_id"))
                if isinstance(receipt.get("readiness"), Mapping)
                and receipt["readiness"].get("runtime_id")
                else None
            ),
        )
        if isinstance(exc, CandidateApplicationUpgradeError):
            raise CandidateApplicationUpgradeError(
                exc.code,
                str(exc),
                receipt=receipt,
            ) from exc
        raise CandidateApplicationUpgradeError(
            "candidate_application_upgrade_startup_failed",
            "Candidate application runtime did not start with matching readiness evidence.",
            receipt=receipt,
        ) from exc
    receipt["outcome"] = str(migration["outcome"])
    receipt["status"] = "ready"
    return receipt


__all__ = [
    "CandidateApplicationUpgradeError",
    "reset_development_database",
    "upgrade_application_database",
    "upgrade_candidate_application",
]
