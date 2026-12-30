"""The characteristics of a served application, announced when it is ready.

An ASGI server that starts the application announces it once: as a report on a development
terminal, else as one structured log line. A CLI command, an MCP stdio server, or an
in-process call leases the application, so it announces nothing. The same facts are in the
``startup_report`` of an installed runtime's status.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import sys
import sysconfig
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from typing import Any, Literal, TextIO

from sqlalchemy.engine import make_url

from stackemic.core.execution.policies.auth import auth_policy_requires_identity
from stackemic.core.execution.policies.normalize import normalize_policies
from stackemic.databases.sqlite import is_sqlite_memory_url
from stackemic.runtime.internal.identity import validate_runtime_origin
from stackemic.runtime.services.schema_management.messages import REVISION_COMMAND
from stackemic.workers import current_worker

StartupReport = Literal["auto", "off"]

_EVENT = "stackemic.startup_report"
_LOGGER = logging.getLogger("stackemic.runtime.startup")
_FREE_THREADED_BUILD = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
_DISPLAY_NAMES = {"fastapi": "FastAPI", "starlette": "Starlette", "sqlite": "SQLite"}
_LISTED_PATHS = 3
_IN_MEMORY_NOTICE = (
    "Worker pools are off: a database in memory belongs to one process. "
    "Every endpoint runs in the main process."
)


def normalize_startup_report(value: Any) -> StartupReport:
    if value == "auto":
        return "auto"
    if value == "off":
        return "off"
    raise ValueError("startup_report must be one of: auto, off")


def serve_when_ready(instance: Any) -> None:
    """Start the worker pools and announce the application with its outermost ASGI lifespan.

    Call it after every mount added its lifespan: a preserved application or an MCP server
    that fails to start must not follow a report that says ready. A lease runs the inner
    lifespan of the application, so it starts no pool and announces nothing.
    """

    router = getattr(instance.app, "router", None)
    lifespan = getattr(router, "lifespan_context", None)
    if router is None or not callable(lifespan):
        return

    @asynccontextmanager
    async def _served(app: Any) -> AsyncIterator[Any]:
        # A wrong declaration stops the start before the application opens anything.
        pooled = _load_pools(instance)
        async with lifespan(app) as state:
            try:
                if pooled:
                    await instance.workers.start()
                _announce(instance)
                yield state
            finally:
                await instance.workers.stop()

    router.lifespan_context = _served


def _load_pools(instance: Any) -> bool:
    """Read ``workers.py`` and return whether its pools must start."""

    from stackemic.runtime.workers.source import load_worker_pools

    # A worker loads the application that the main process serves; it has no pools.
    if current_worker() is not None or load_worker_pools(instance) is None:
        return False
    if not is_sqlite_memory_url(str(instance.database_url)):
        return True
    if instance.startup_report == "off" or instance._lifecycle.is_preserved:
        _LOGGER.warning(_IN_MEMORY_NOTICE)
    return False


def startup_facts(instance: Any) -> dict[str, Any] | None:
    """The characteristics, or ``None`` until an ASGI server started the application.

    A status poll reads them, so all but the interpreter state comes from the start.
    """

    facts = getattr(getattr(instance, "runtime_state", None), "startup_facts", None)
    if facts is None:
        return None
    current = {**facts, "python": _python()}
    return {**current, "notices": _notices(current)}


def _announce(instance: Any) -> None:
    # The report is diagnostic: it must not stop the start that it describes.
    try:
        instance.runtime_state.startup_facts = _collect(instance)
        facts = startup_facts(instance)
        if (
            facts is not None
            and instance.startup_report != "off"
            and not instance._lifecycle.is_preserved
        ):
            _emit(facts)
    except Exception:  # noqa: BLE001 - see above
        _LOGGER.warning("The startup report failed.", exc_info=True)


def _collect(instance: Any) -> dict[str, Any]:
    routes = tuple(instance.config.iter_routes())
    origin = validate_runtime_origin(instance.runtime_origin) or validate_runtime_origin(
        os.environ.get("STACKEMIC_DEVTOOLS_ORIGIN")
    )
    prefix = str(instance.prefix)
    return {
        "application": str(instance.name),
        "mode": str(instance.mode),
        "ready_seconds": _ready_seconds(),
        "http": {
            "adapter": str(instance.primary_adapter_name),
            "routes": len(routes),
            "prefix": prefix,
            "url": None if origin is None else f"{origin}{prefix}",
        },
        "mcp": _mcp_servers(
            instance.outputs.get("fastmcp"),
            {
                route.id: f"{route.owner}.{route.method_name}"
                for route in routes
                if _needs_caller(instance, route)
            },
        ),
        "applications": [
            {"name": child.name, "mount_path": child.mount_path}
            for child in instance._application_contributions
            if child.mode == "preserve"
        ],
        "database": {
            "backend": str(instance.database_runtime.backend_name),
            "in_memory": make_url(str(instance.database_url)).database in {None, "", ":memory:"},
            "journal_mode": getattr(instance.database, "journal_mode", None),
        },
        "schema": {
            "management": instance.schema_management.mode,
            "model_differences": instance.runtime_state.model_differences,
        },
        "jobs": instance.jobs is not None,
        "processes": int(os.environ.get("STACKEMIC_SERVER_PROCESSES") or 1),
        "workers": instance.workers.describe(),
        "auth": {
            "configured": bool(instance.has_runtime_capability("auth")),
            "public_routes": sum(not _needs_caller(instance, route) for route in routes),
            "closed_by_root": sum(_closed_by_root(instance, route) for route in routes),
        },
        "limits": {
            "sync_workers": instance.sync_worker_limit,
            "request_timeout_seconds": instance.request_timeout_seconds,
        },
    }


def _ready_seconds() -> float | None:
    """The age of the process, or ``None`` without psutil, which the core does not require."""

    try:
        import psutil
    except ImportError:
        return None
    return round(max(time.time() - psutil.Process().create_time(), 0.0), 2)


def _ready(facts: Mapping[str, Any]) -> str:
    seconds = facts["ready_seconds"]
    return "ready" if seconds is None else f"ready in {seconds:.1f} s"


def _needs_caller(instance: Any, route: Any) -> bool:
    policies = instance._executor.bindings_for(route).policy_engine.resolved_policies(route)
    return bool(auth_policy_requires_identity(policies.get("auth")))


def _closed_by_root(instance: Any, route: Any) -> bool:
    """A merged child route with ``auth=False`` that a policy of the root closes."""

    auth = normalize_policies(route.options.policies).get("auth") or {}
    return bool(
        route.application_id and auth.get("enabled") is False and _needs_caller(instance, route)
    )


def _python() -> dict[str, Any]:
    return {
        "version": platform.python_version(),
        "free_threaded": _FREE_THREADED_BUILD,
        "gil_enabled": _gil_enabled(),
        "cpu_count": getattr(os, "process_cpu_count", os.cpu_count)() or 1,
    }


def _mcp_servers(output: Any, closed: Mapping[str, str]) -> list[dict[str, Any]]:
    """The MCP servers. ``closed`` names the routes that need a caller over HTTP."""

    servers = dict(getattr(output, "metadata", None) or {}).get("servers") or {}
    described = []
    for name, server in servers.items():
        paths = [
            transport["path"]
            for transport in (server.get("transports") or {}).values()
            if transport.get("path")
        ]
        public = server.get("public_routes") or () if paths else ()
        described.append(
            {
                "server": str(name),
                "application": server.get("application"),
                "endpoints": len(server.get("routes") or ()),
                "paths": paths,
                "opened": [closed[route] for route in public if route in closed],
                # Sessions and result snapshots live in the memory of one process.
                "one_process": bool(paths)
                and (not server.get("stateless_http") or bool(server.get("infrastructure"))),
            }
        )
    return described


def _gil_enabled() -> bool:
    probe = getattr(sys, "_is_gil_enabled", None)
    return True if probe is None else bool(probe())


def _gil_flag() -> int | None:
    """``1`` when ``PYTHON_GIL`` or ``-X gil`` keeps the GIL on, ``None`` by default."""

    return getattr(sys.flags, "gil", None)


def _notices(facts: Mapping[str, Any]) -> list[dict[str, str]]:
    notices: list[dict[str, str]] = []
    python = facts["python"]
    if python["free_threaded"] and python["gil_enabled"] and _gil_flag() != 1:
        notices.append(
            {
                "code": "gil_enabled_by_import",
                "message": "The GIL is on: an imported package does not support free-threading. "
                "Python names it in a RuntimeWarning when it imports the package.",
            }
        )
    overridden = facts["auth"]["closed_by_root"]
    if overridden:
        notices.append(
            {
                "code": "public_routes_closed_by_root",
                "message": f"{_count(overridden, 'route')} of merged applications "
                f"{'sets' if overridden == 1 else 'set'} auth=False, but the auth policy of the "
                "root application closes "
                f'{"it" if overridden == 1 else "them"}. Remove "auth" from policy_defaults of '
                "the root to open them, or keep it to require a caller.",
            }
        )
    closed = facts["http"]["routes"] - facts["auth"]["public_routes"] - overridden
    if closed and not facts["auth"]["configured"]:
        notices.append(
            {
                "code": "closed_routes_without_auth",
                "message": f"{_count(closed, 'route')} {'refuses' if closed == 1 else 'refuse'} "
                "anonymous calls, but the application has no Auth plugin and no auth_policy. "
                "Add one, or set auth=False on a public route.",
            }
        )
    for server in facts["mcp"]:
        opened = server.get("opened")
        if opened:
            notices.append(
                {
                    "code": "mcp_opens_routes",
                    "message": f'The MCP server {server["server"]!r} has access="public", so '
                    f"anonymous callers of {server['paths'][0]} can run "
                    f"{_count(len(opened), 'endpoint')} that the HTTP API closes: "
                    f'{", ".join(_listed(opened))}. Remove access="public" to keep the rule of '
                    "each route.",
                }
            )
    if facts.get("processes", 1) > 1:
        single = [server["server"] for server in facts["mcp"] if server.get("one_process")]
        if single:
            notices.append(
                {
                    "code": "mcp_needs_one_process",
                    "message": f"{facts['processes']} processes do not share MCP sessions or "
                    f"result snapshots: {', '.join(_listed(single))}. Set "
                    'http_app_options={"stateless_http": True} and '
                    'tool_content={"decomposition": "never"}, or run one process.',
                }
            )
    differences = facts["schema"]["model_differences"]
    if differences:
        notices.append(
            {
                "code": "models_differ_from_revisions",
                "message": f"The models differ from the revisions "
                f"({_count(differences, 'change')}). Write a revision: {REVISION_COMMAND}",
            }
        )
    workers = facts.get("workers")
    if workers and not workers["running"]:
        notices.append({"code": "worker_pools_off_in_memory", "message": _IN_MEMORY_NOTICE})
    if workers and workers["main_only"]:
        notices.append(
            {
                "code": "worker_routes_in_main_process",
                "message": "These selected endpoints run in the main process: "
                f"{', '.join(_listed(workers['main_only']))}.",
            }
        )
    if workers and workers["running"] and workers["streams"]:
        notices.append(
            {
                "code": "worker_pool_streams",
                "message": "Open streams can hold every worker of these pools: "
                f"{', '.join(workers['streams'])}. Give the streams their own pool, or set "
                'resilience={"max_concurrency": ...} on them.',
            }
        )
    return notices


def _count(number: int, noun: str) -> str:
    plural = f"{noun}es" if noun.endswith("s") else f"{noun}s"
    return f"{number} {noun if number == 1 else plural}"


def _listed(values: Iterable[str]) -> list[str]:
    items = list(values)
    hidden = len(items) - _LISTED_PATHS
    return [*items[:_LISTED_PATHS], f"+{hidden} more"] if hidden > 0 else items


def _rows(facts: Mapping[str, Any]) -> list[tuple[str, str]]:
    python, http, database = facts["python"], facts["http"], facts["database"]
    suffix = "t" if python["free_threaded"] else ""
    gil = "on" if python["gil_enabled"] else "off"
    rows = [
        (
            "Python",
            f"{python['version']}{suffix}, GIL {gil}, {_count(python['cpu_count'], 'core')}",
        ),
        (
            "HTTP",
            f"{_DISPLAY_NAMES.get(http['adapter'], http['adapter'])}, "
            f"{_count(http['routes'], 'route')}, {http['url'] or http['prefix'] or '/'}",
        ),
    ]
    servers = facts["mcp"]
    if servers:
        # The first transport of a server is enough to find it.
        paths = [
            f"{path} (from {server['application']})" if server.get("application") else path
            for server in servers
            for path in server["paths"][:1]
        ]
        endpoints = sum(server["endpoints"] for server in servers)
        rows.append(
            (
                "MCP",
                ", ".join(
                    [
                        _count(len(servers), "server"),
                        _count(endpoints, "endpoint"),
                        *_listed(paths),
                    ]
                ),
            )
        )
    if facts["applications"]:
        children = (f"{child['name']} ({child['mount_path']})" for child in facts["applications"])
        rows.append(("Apps", ", ".join(_listed(children))))
    backend = _DISPLAY_NAMES.get(database["backend"], database["backend"])
    if database["in_memory"]:
        rows.append(("Database", f"{backend} (in memory)"))
    else:
        journal = database["journal_mode"]
        if journal:
            journal = "WAL" if journal == "wal" else f"{journal} journal"
        schema = (
            "models differ from the revisions"
            if facts["schema"]["model_differences"]
            else "schema up to date"
        )
        rows.append(
            ("Database", f"{backend} ({journal}), {schema}" if journal else f"{backend}, {schema}")
        )
    workers = facts.get("workers")
    if workers and workers["running"]:
        pools = (
            f"{pool['name']} ({_count(pool['processes'], 'process')}, "
            f"{_count(pool['endpoints'], 'endpoint')})"
            for pool in workers["pools"]
        )
        rows.append(("Workers", ", ".join(pools)))
    limits = facts["limits"]
    rows += [
        ("Jobs", "on" if facts["jobs"] else "off"),
        (
            "Limits",
            f"{_count(limits['sync_workers'], 'sync worker')}, "
            f"{limits['request_timeout_seconds']:g} s request timeout",
        ),
        ("Auth", _auth_row(facts["auth"], http["routes"])),
    ]
    return rows


def _auth_row(auth: Mapping[str, Any], routes: int) -> str:
    public = auth["public_routes"]
    share = "no public routes" if not public else f"{public} of {_count(routes, 'route')} public"
    return f"{'on' if auth['configured'] else 'off'}, {share}"


def render_startup_report(facts: Mapping[str, Any], *, color: bool) -> str:
    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    lines = [f"{paint(facts['application'], '1')} · {facts['mode']} · {_ready(facts)}"]
    lines += [f"  {paint(f'{label:<10}', '2')} {value}" for label, value in _rows(facts)]
    lines += [f"  {paint('!', '1;33')} {notice['message']}" for notice in facts["notices"]]
    return "\n".join(lines) + "\n"


def _summary(facts: Mapping[str, Any]) -> str:
    rows = [f"{label} {value}" for label, value in _rows(facts)]
    notices = [notice["message"] for notice in facts["notices"]]
    return "; ".join([f"{facts['application']} is {_ready(facts)}", *rows, *notices])


def _stderr() -> TextIO | None:
    return sys.stderr


def _emit(facts: dict[str, Any]) -> None:
    # Standard output belongs to the protocols and the commands of the application.
    stream = _stderr()
    if facts["mode"] == "dev" and stream is not None and stream.isatty():
        color = os.environ.get("NO_COLOR") is None and os.environ.get("TERM") != "dumb"
        stream.write(render_startup_report(facts, color=color))
        stream.flush()
        return
    level = logging.WARNING if facts["notices"] else logging.INFO
    if _LOGGER.hasHandlers():
        _LOGGER.log(level, "%s", _summary(facts), extra={"event": _EVENT, "startup_report": facts})
    elif stream is not None:
        # Python drops an INFO record when nobody configured logging.
        line = {"event": _EVENT, "level": logging.getLevelName(level).lower(), **facts}
        stream.write(json.dumps(line) + "\n")
        stream.flush()


__all__ = [
    "StartupReport",
    "normalize_startup_report",
    "render_startup_report",
    "serve_when_ready",
    "startup_facts",
]
