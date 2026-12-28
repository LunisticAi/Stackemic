"""Readiness and health payload helpers."""

from __future__ import annotations

import inspect
import logging
from datetime import datetime, timezone
from typing import Any

import anyio
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from stackemic.databases.migrations import MigrationError, migration_status
from stackemic.runtime.services.schema_management import (
    DB_READINESS_FAILURE_CODES,
    SCHEMA_CODE_DATABASE_UNAVAILABLE,
    SCHEMA_CODE_NOT_READY,
    SchemaManagementRemediation,
    build_schema_management_remediation,
    render_schema_management_server_log,
    resolve_schema_context,
    resolve_schema_management_config,
)
from stackemic.runtime.services.schema_management.target import (
    migration_target,
    process_databases,
)
from stackemic.runtime.services.sessions.leases import (
    close_async_session_lease,
    close_sync_session_lease,
    open_async_session_lease,
    open_sync_session_lease,
)
from stackemic.version import __version__

_READINESS_CODES = {
    "config_missing",
    "routes_missing",
    "session_probe_unavailable",
    "session_probe_failed",
    "probe_timeout",
    "database_missing",
    "database_unavailable",
    "schema_not_ready",
    "plugin_readiness_failed",
    "vector_readiness_failed",
    "lancedb_unavailable",
    "sqlite_vectors_unavailable",
    "job_runtime_failed",
    "ok",
}

_LOGGER = logging.getLogger(__name__)


def _normalize_readiness_code(code: Any) -> str:
    candidate = str(code or "").strip()
    if candidate in _READINESS_CODES:
        return candidate
    return "plugin_readiness_failed"


def _readiness_db_remediation(
    *,
    code: str,
    instance: Any,
) -> tuple[Any, SchemaManagementRemediation] | None:
    if code not in DB_READINESS_FAILURE_CODES:
        return None
    context = resolve_schema_context(instance)
    return context, build_schema_management_remediation(project_root=context.project_root)


def _log_db_management_cli_guidance(
    *,
    code: str,
    context: Any,
    remediation: SchemaManagementRemediation,
) -> None:
    commands = list(remediation.commands)
    routed_log = render_schema_management_server_log(
        route="readiness.db",
        status="failed",
        reason=code,
        project_key=context.project_key,
        db_url=context.db_url,
        commands=commands,
    )
    _LOGGER.warning(
        (
            "stackemic.readiness.db_management_guidance: "
            f"readiness_code={code}. {remediation.message}\n\n{routed_log}"
        ),
        extra={
            "event": "stackemic.readiness.db_management_guidance",
            "readiness_code": code,
            "remediation_summary": remediation.message,
            "cli_commands": commands,
            "message_cli_hint": remediation.message,
        },
    )


def _probe_sql_text(session_db: Any) -> bool:
    execute = getattr(session_db, "execute", None)
    if not callable(execute):
        raise TypeError("session object must define execute()")

    result = execute(text("SELECT 1"))
    if inspect.isawaitable(result):
        raise TypeError("session execute returned awaitable; use async session probe path")
    return True


def _check_session_probe_sync(instance: Any) -> tuple[bool, str]:
    session_factory = getattr(instance, "session_factory", None)
    if session_factory is None:
        return False, "session_probe_unavailable"

    try:
        lease = open_sync_session_lease(session_factory)
    except TypeError:
        return False, "session_probe_unavailable"
    try:
        _probe_sql_text(lease.db)
        return True, "ok"
    except Exception:
        return False, "session_probe_failed"
    finally:
        close_sync_session_lease(lease)


async def _check_session_probe_async(instance: Any) -> tuple[bool, str]:
    session_factory = getattr(instance, "session_factory", None)
    if session_factory is None:
        return False, "session_probe_unavailable"

    try:
        lease = await open_async_session_lease(session_factory)
        try:
            result = lease.db.execute(text("SELECT 1"))
            if inspect.isawaitable(result):
                await result
            return True, "ok"
        except Exception:
            return False, "session_probe_failed"
        finally:
            await close_async_session_lease(lease)
    except Exception:  # pragma: no cover - defensive path
        return False, "session_probe_failed"


def _job_runtime_failed(instance: Any) -> bool:
    from stackemic.runtime.jobs.runtime import JobRuntimeState

    jobs = getattr(instance, "jobs", None)
    return getattr(jobs, "state", None) is JobRuntimeState.FAILED


async def _probe_readiness(instance: Any) -> tuple[bool, str]:
    if not bool(getattr(instance, "config", None)):
        return False, "config_missing"
    if not bool(getattr(instance, "routes", None)):
        return False, "routes_missing"
    if _job_runtime_failed(instance):
        return False, "job_runtime_failed"

    async def _probe_session_and_plugins() -> tuple[bool, str]:
        ok, code = await _check_session_probe_async(instance)
        if not ok:
            return False, code
        schema_ok, schema_code = _check_schema_readiness(instance)
        if not schema_ok:
            return False, schema_code

        plugin_manager = getattr(instance, "_plugin_manager", None)
        evaluate = getattr(plugin_manager, "evaluate_readiness", None)
        if not callable(evaluate):
            return True, "ok"
        try:
            plugin_ok, plugin_code = await evaluate(instance)
        except Exception:
            return False, "plugin_readiness_failed"
        if not plugin_ok:
            return False, plugin_code
        vector_ok, vector_code = await _check_vector_backend_readiness(instance)
        if not vector_ok:
            return False, vector_code
        return True, "ok"

    timeout_seconds = float(getattr(instance, "readiness_timeout_seconds", 0.25))
    with anyio.move_on_after(timeout_seconds) as scope:
        ok, code = await _probe_session_and_plugins()
    if scope.cancel_called:
        return False, "probe_timeout"
    return ok, _normalize_readiness_code(code)


def _check_schema_readiness(instance: Any) -> tuple[bool, str]:
    """Check the database of the host, then of each application that it mounts in preserve mode."""

    for item in reversed(process_databases(instance)):
        ok, code = _check_application_schema(item.instance)
        if not ok:
            return False, code
    return True, "ok"


def _check_application_schema(instance: Any) -> tuple[bool, str]:
    config = resolve_schema_management_config(
        getattr(instance, "schema_management", None),
        runtime_mode=str(getattr(instance, "mode", "") or ""),
    )
    if config.mode == "bootstrap":
        return True, "ok"
    try:
        target = migration_target(instance)
        if target.database is None:
            # Startup prepared the in-memory database; there is no persisted state to verify.
            return True, "ok"
        with instance.database_runtime.engine.connect() as connection:
            status = migration_status(target, connection)
    except (SQLAlchemyError, OSError):
        return False, SCHEMA_CODE_DATABASE_UNAVAILABLE
    except MigrationError:
        # The revision files cannot be applied as one history: no database state is ready.
        return False, SCHEMA_CODE_NOT_READY
    if (
        not all(scope.has_application_revisions for scope in target.scopes())
        or not status.is_current
    ):
        return False, SCHEMA_CODE_NOT_READY
    return True, "ok"


async def _check_vector_backend_readiness(instance: Any) -> tuple[bool, str]:
    provider_name = getattr(instance, "vector_backend_name", None)
    if not provider_name:
        return True, "ok"
    provider = getattr(instance, "vector_backend_provider", None)
    check = getattr(provider, "check_vector_readiness", None)
    if not callable(check):
        return True, "ok"
    try:
        result = check(instance)
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        return False, "vector_readiness_failed"
    if result is True:
        return True, "ok"
    if result is False:
        return False, "vector_readiness_failed"
    if isinstance(result, tuple) and result:
        ok = bool(result[0])
        code = str(result[1]) if len(result) > 1 else "vector_readiness_failed"
        return ok, "ok" if ok else code
    return False, "vector_readiness_failed"


def build_health_payload(instance: Any) -> dict[str, Any]:
    payload = {
        "status": "ok",
        "name": getattr(instance, "name", None) or "stackemic",
        "version": __version__,
    }
    payload["activations"] = _activation_snapshot(instance)
    payload["sync_workers"] = _sync_worker_snapshot(instance)
    return payload


async def build_readiness_result(instance: Any) -> tuple[dict[str, Any], int]:
    ok, code = await _probe_readiness(instance)
    db_remediation = _readiness_db_remediation(code=code, instance=instance)
    status_code = 200 if ok else 503
    instrumentor = getattr(instance, "_telemetry_instrumentor", None)
    record_result = getattr(instrumentor, "record_readiness_result", None)
    if callable(record_result):
        record_result(ok, code)
    if not ok:
        if db_remediation is not None:
            context, remediation = db_remediation
            _log_db_management_cli_guidance(
                code=code,
                context=context,
                remediation=remediation,
            )
        if not callable(record_result):
            record_failure = getattr(instrumentor, "record_readiness_failure", None)
            if callable(record_failure):
                record_failure(code)

    payload: dict[str, Any] = {
        "ok": ok,
        "code": code,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "activations": _activation_snapshot(instance),
        "sync_workers": _sync_worker_snapshot(instance),
    }
    network = getattr(instance, "network", None)
    if network is not None:
        payload["network"] = {"state": network.state}
        reason = getattr(network, "membership_reason", None)
        if reason is not None:
            payload["network"]["reason"] = reason
    jobs_state = getattr(getattr(instance, "jobs", None), "state", None)
    if jobs_state is not None:
        payload["jobs"] = {"state": jobs_state.value}
    if db_remediation is not None:
        payload["hint"] = db_remediation[1].message
    return payload, status_code


def _activation_snapshot(instance: Any) -> dict[str, Any]:
    snapshot = getattr(getattr(instance, "_executor", None), "activation_snapshot", None)
    return dict(snapshot() if callable(snapshot) else {})


def _sync_worker_snapshot(instance: Any) -> dict[str, Any]:
    snapshot = getattr(getattr(instance, "_executor", None), "sync_worker_snapshot", None)
    return dict(snapshot() if callable(snapshot) else {})
