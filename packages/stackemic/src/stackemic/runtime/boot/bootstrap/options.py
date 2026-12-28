from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from sqlalchemy.engine import make_url

from stackemic.core.errors import SQLiteBusyTimeoutWarning
from stackemic.databases import DatabaseContext
from stackemic.databases.sqlite_locks import warn_at_caller
from stackemic.runtime.application_service.paths import canonical_app_name
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.boot.config.database import build_database
from stackemic.runtime.boot.config.options import (
    normalize_runtime_options,
    normalize_schema_management_option,
    resolve_debug_errors,
)
from stackemic.runtime.serve.startup_report import normalize_startup_report


def init_database_and_options(
    state: RuntimeState,
    instance: Any,
    *,
    database: Any,
    project_root: Path,
    configured_project_root: Any,
    configured_project_key: Any,
    prefix: str,
    cors: Any,
    mode: str,
    runtime_tools: str | Mapping[str, Mapping[str, object]] | None,
    readiness_timeout_seconds: float,
    request_timeout_seconds: float,
    shutdown_timeout_seconds: float,
    sync_worker_limit: int,
    startup_report: str,
    debug_errors: bool | None,
    schema_management: Any,
) -> RuntimeState:
    (
        instance.prefix,
        instance.cors,
        instance.mode,
        instance.runtime_tools,
        instance.readiness_timeout_seconds,
        instance.request_timeout_seconds,
        instance.shutdown_timeout_seconds,
        instance.sync_worker_limit,
    ) = normalize_runtime_options(
        prefix=prefix,
        cors=cors,
        mode=mode,
        runtime_tools=runtime_tools,
        readiness_timeout_seconds=readiness_timeout_seconds,
        request_timeout_seconds=request_timeout_seconds,
        shutdown_timeout_seconds=shutdown_timeout_seconds,
        sync_worker_limit=sync_worker_limit,
    )
    instance.startup_report = normalize_startup_report(startup_report)
    instance.debug_errors = resolve_debug_errors(
        debug_errors,
        mode=instance.mode,
    )
    instance.schema_management = normalize_schema_management_option(
        schema_management,
        runtime_mode=instance.mode,
    )
    database_runtime = build_database(
        database,
        context=DatabaseContext(
            app_name=str(getattr(instance, "name", "stackemic")),
            mode=instance.mode,
            project_root=project_root,
        ),
    )
    _warn_when_lock_wait_reaches_request_deadline(database, instance.request_timeout_seconds)
    instance.database = database
    instance.database_runtime = database_runtime
    instance.session_factory = database_runtime.session_factory
    instance.database_url = database_runtime.db_url
    state.database_runtime = database_runtime
    _validate_verified_file_database_identity(
        instance,
        configured_project_key=configured_project_key,
        configured_project_root=configured_project_root,
    )
    return state


def _warn_when_lock_wait_reaches_request_deadline(
    database: Any, request_timeout_seconds: float
) -> None:
    lock_wait = getattr(database, "lock_wait_seconds", None)
    if not isinstance(lock_wait, (int, float)) or lock_wait < request_timeout_seconds:
        return
    warn_at_caller(
        f"SQLite busy_timeout_seconds ({lock_wait:g} s) reaches request_timeout_seconds "
        f"({request_timeout_seconds:g} s). A write that waits for the lock passes the request "
        "deadline first: its caller gets a request timeout instead of a busy error, and a "
        "synchronous handler waits on, detached, after its caller has stopped waiting. Set "
        "busy_timeout_seconds below request_timeout_seconds.",
        SQLiteBusyTimeoutWarning,
    )


def _validate_verified_file_database_identity(
    instance: Any,
    *,
    configured_project_key: Any,
    configured_project_root: Any,
) -> None:
    if getattr(instance.schema_management, "mode", None) != "verify":
        return
    parsed = make_url(str(instance.database_url))
    if parsed.get_backend_name() != "sqlite" or parsed.database in {
        None,
        "",
        ":memory:",
    }:
        return

    application = getattr(instance, "name", None)
    if not isinstance(application, str):
        raise ValueError("File-backed schema verification requires a canonical application name.")
    try:
        canonical = canonical_app_name(application)
    except ValueError as exc:
        raise ValueError(
            "File-backed schema verification requires a canonical application name."
        ) from exc
    if canonical != application:
        raise ValueError("File-backed schema verification requires a canonical application name.")

    if (
        not isinstance(configured_project_key, str)
        or not configured_project_key
        or configured_project_key != configured_project_key.strip()
    ):
        raise ValueError(
            "File-backed schema verification requires an explicit nonblank project_key."
        )

    try:
        configured_root = Path(configured_project_root).expanduser()
        canonical_root = configured_root.resolve()
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(
            "File-backed schema verification requires an explicit absolute existing project_root."
        ) from exc
    if (
        not configured_root.is_absolute()
        or configured_root != canonical_root
        or not canonical_root.is_dir()
    ):
        raise ValueError(
            "File-backed schema verification requires an explicit absolute existing project_root."
        )


__all__ = ["init_database_and_options"]
