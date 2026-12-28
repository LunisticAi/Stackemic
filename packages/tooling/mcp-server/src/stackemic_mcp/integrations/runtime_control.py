"""Safe control and diagnostics for installed local application runtimes."""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

import psutil
from stackemic.errors import ConflictError, NotFoundError, PermissionDeniedError, StackemicError
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeDisabled,
    RuntimeStatus,
    stop_application_runtime,
)
from stackemic.runtime.application_service.app_registry import list_apps as registry_list_apps
from stackemic.runtime.application_service.disabled import (
    DisabledRuntime,
    read_disabled_runtime,
)
from stackemic.runtime.application_service.paths import (
    environment_runtime_profile,
    runtime_home,
    runtime_profile,
    select_runtime_profile,
    service_log_file,
    startup_error_file,
)
from stackemic.tooling.trust import is_trusted

try:
    from stackemic.runtime.codegen.catalog.runtime_registry import iter_runtime_instances
except ImportError:  # pragma: no cover - supports older Stackemic installations

    def iter_runtime_instances() -> Iterator[dict[str, Any]]:
        return iter(())


_MAX_LOG_BYTES = 256 * 1024
_MAX_LOG_RECORDS = 500
_MAX_SCANNED_RECORDS = 5000
_MAX_FILTER_LENGTH = 256
_MAX_CURSOR_LENGTH = 8192
_CURSOR_SECRET = secrets.token_bytes(32)
_SAFE_INSTANCE_FIELDS = {
    "version",
    "instance_id",
    "project_key",
    "app_name",
    "pid",
    "registered_at",
    "last_seen_at",
    "artifacts_etag",
    "artifacts_updated_at",
}
# A name and its separator, also when the text is JSON or a Python value inside a string. The
# last form is a command line, ``--password X`` or ``["--password", "X"]``, or a header pair.
_NAME = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<name>(?:(?:api|access|private|database|db) )?[A-Za-z0-9_-]++)"
    r"(?P<closing>\\*+[\"'])?+(?:\\*+\s*+(?P<separator>[:=])\s*+|(?:\s*+,\s*+|[ \t]++)(?=[^\s-]))",
    re.IGNORECASE,
)
_ANNOTATION = re.compile(r"[A-Za-z_][A-Za-z0-9_.|\[\] ]{0,60}=\s*")
# The value can have a prefix or a wrapper: b"...", SecretStr("...").
_OPENING_QUOTE = re.compile(
    r"(?:[A-Za-z_][A-Za-z0-9_.]{0,60}\()?[bBfFrRuU]{0,2}"
    r"(?P<mark>(?P<escape>\\*)(?P<quote>\"\"\"|'''|[\"']))"
)
_QUOTED_TEXT = {
    quote: re.compile(rf"(?:[^{quote}\\]|\\.)*+{quote}", re.DOTALL) for quote in ("'", '"')
}
_WORD = re.compile(r"\S*")
_JSON_WORD = re.compile(r"[^\s,}\]]*")
_REST_OF_LINE = re.compile(r"[^\r\n]*")
_TEXT_BLOCK = re.compile(r"[|>][+-]?[ \t]*(?:\r?\n[ \t]+[^\r\n]*)+")  # YAML
_NUMBER = re.compile(r"\d+(?:\.\d+)?(?![\w-]|\.\w)")
_SCHEME = re.compile(r"(?i)(?:api-?key|basic|bearer|digest|negotiate|token)[ \t]+(?=\S)")
_BRACKETS = re.compile(
    r"(?P<open>[\[({])|(?P<close>[\])}])|(?P<escaped>\\+[\"'])|(?P<end>[\r\n]|\Z)"
    r"|\"(?:[^\"\\\r\n]|\\[^\r\n])*+\"?|'(?:[^'\\\r\n]|\\[^\r\n])*+'?"
)
_SECRET_WORD = re.compile(
    r"(?:token|password|passwd|pwd|passphrase|secret|credential|authorization|cookie"
    r"|(?:api|access|private)key|(?:database|db)url)s?"
)
_SECRET_PAIRS = {
    *(
        (word, key)
        for word in ("api", "access", "private", "signing", "encryption")
        for key in ("key", "keys")
    ),
    *((word, "url") for word in ("database", "db")),
}
_REDACTED = "[REDACTED]"
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
    r".*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_DATABASE_ADDRESS = re.compile(
    r"(?i)\b(?:postgres|mysql|sqlite|postgresql)://(?:[^\s\"'\\]|'(?![\s,:)\]}]|\Z)|\\(?![\"'\\]))+"
)
_USER_INFORMATION = re.compile(r"(?<=://)(?:[^\s/\"\\]|\"(?![\s,:)\]}]|\Z)|\\(?![\"'\\]))*@")
_JSON_CONSTANT = re.compile(r"(?:null|None|true|True|false|False|\d+)(?![\w.-])")


class RuntimeAppUnknown(NotFoundError):
    code = "runtime_app_unknown"
    safe_to_expose = True


class RuntimeAppNotLaunchable(ConflictError):
    code = "runtime_app_not_launchable"
    safe_to_expose = True


class RuntimeAppDisabled(ConflictError):
    """A user disabled the application. No tool of this server enables it."""

    code = "application_runtime_disabled"
    safe_to_expose = True


class RuntimeControlDisabled(PermissionDeniedError):
    code = "runtime_control_disabled"
    safe_to_expose = True


class RuntimeUnavailable(StackemicError):
    status = 503
    code = "runtime_unavailable"
    safe_to_expose = True


def _stackemic_command(*arguments: str) -> str:
    """A command line that runs the Stackemic CLI with ``arguments`` on this machine.

    An installed developer server brings its own Python and puts no ``stackemic`` on the PATH.
    """

    program = (
        ["stackemic"]
        if shutil.which("stackemic")
        else [sys.executable, "-m", "stackemic.tooling.cli"]
    )
    command = [*program, *arguments]
    return subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command)


def _process_is_alive(pid: object) -> bool:
    if not isinstance(pid, int):
        return True  # The record does not name its process.
    try:
        return bool(psutil.Process(pid).status() != psutil.STATUS_ZOMBIE)
    except (psutil.NoSuchProcess, ValueError):
        return False
    except psutil.AccessDenied:
        return True


def _start_workspace_runtime(application: dict[str, object]) -> dict[str, Any]:
    app_name = str(application["app_name"])
    project_root = Path(str(application["project_root"])).expanduser().resolve()
    if not project_root.is_dir():
        raise RuntimeAppNotLaunchable(
            f"Application '{app_name}' project directory is not available"
        )
    if not is_trusted(project_root):
        raise RuntimeControlDisabled(
            f"project {project_root} is not trusted; run "
            f"`{_stackemic_command('trust', 'add', str(project_root))}`"
        )

    relative_python = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
    project_python = project_root / ".venv" / relative_python
    if project_python.exists():
        executable = project_python.resolve()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeAppNotLaunchable(
                f"Application '{app_name}' project interpreter is not executable"
            )
        command = [str(project_python), "-m", "stackemic.tooling.cli"]
    else:
        uv = shutil.which("uv")
        if uv is None:
            raise RuntimeAppNotLaunchable(
                f"Application '{app_name}' has no .venv interpreter and uv is unavailable"
            )
        command = [
            str(Path(uv).resolve()),
            "run",
            "--no-sync",
            "--project",
            str(project_root),
            "python",
            "-m",
            "stackemic.tooling.cli",
        ]

    try:
        completed = subprocess.run(
            [*command, "runtime", "start", app_name],
            cwd=project_root,
            env=os.environ.copy(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeUnavailable(
            f"Application '{app_name}' workspace runtime start timed out"
        ) from exc

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        message = redact(completed.stderr.strip()) or "workspace runtime returned invalid output"
        raise RuntimeUnavailable(f"Application '{app_name}' could not start: {message}") from exc
    if not isinstance(payload, dict) or payload.get("application") != app_name:
        raise RuntimeUnavailable(
            f"Application '{app_name}' workspace runtime returned an invalid receipt"
        )
    if completed.returncode != 0 or payload.get("outcome") == "failed":
        raw_error = payload.get("error")
        error = raw_error if isinstance(raw_error, dict) else {}
        message = redact(str(error.get("message") or "workspace runtime start failed"))
        raise RuntimeUnavailable(
            f"Application '{app_name}' could not start: {message}",
            details={"runtime_code": str(payload.get("code") or "runtime_start_failed")},
        )
    return payload


def redact(value: str) -> str:
    """``value`` without its secrets. The time grows in proportion to the length."""

    value = _PRIVATE_KEY.sub(_REDACTED, value)
    value = _redact_named_values(value)
    value = _BEARER.sub(f"Bearer {_REDACTED}", value)
    value = _DATABASE_ADDRESS.sub(_REDACTED, value)
    return _USER_INFORMATION.sub(f"{_REDACTED}@", value)


def _name_parts(name: str) -> list[str]:
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    parts = re.split(r"[^a-z0-9]+", separated.casefold())
    return [part.rstrip("0123456789") for part in parts]  # DB_PASSWORD2


def _is_secret_name(parts: list[str]) -> bool:
    if parts[-1] == "pass" and len(parts) > 1:  # DB_PASS, but not "pass: 3".
        return True
    # The word can end a joined name, as in PGPASSWORD. "secretary" is not a secret.
    if any(match.end() == len(part) for part in parts for match in _SECRET_WORD.finditer(part)):
        return True
    return any(pair in _SECRET_PAIRS for pair in zip(parts, parts[1:]))


def _redact_named_values(text: str) -> str:
    output: list[str] = []
    position = 0
    while (match := _NAME.search(text, position)) is not None:
        if match["separator"] is None and not _is_pair(match):
            end = match.end("name")
            output.append(text[position:end])
            position = end
            continue
        parts = _name_parts(match["name"])
        is_count = parts[-1] == "tokens" and _NUMBER.match(text, match.end())
        if _is_secret_name(parts) and not is_count:
            output += [text[position : match.start()], _REDACTED]
            position = _value_end(text, match, parts)
        else:
            output.append(text[position : match.end()])
            position = match.end()
    output.append(text[position:])
    return "".join(output)


def _is_pair(name: re.Match[str]) -> bool:
    """Whether the next word is the value of ``name``, without ``:`` or ``=`` between them."""

    if name["name"].startswith("--"):
        return True
    if name["closing"] is None:
        return False
    if "," in name[0]:  # ("x-api-key", "...")
        return _is_secret_name(_name_parts(name["name"]))
    return name["name"].casefold() in {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
    }


def _value_end(text: str, name: re.Match[str], parts: list[str]) -> int:
    start = name.end()
    if {"authorization", "cookie"} & {*parts} and name["closing"] is None:
        return _match_end(_REST_OF_LINE, text, start)
    if name["separator"] == ":" and (annotation := _ANNOTATION.match(text, start)):
        start = annotation.end()  # password: str = "..."
    if opening := _OPENING_QUOTE.match(text, start):
        return _quoted_end(text, opening)
    if text[start : start + 1] in ("[", "{", "("):
        return _brackets_end(text, start)
    if block := _TEXT_BLOCK.match(text, start):
        return block.end()
    if name["closing"] is not None:
        header = {"authorization", "cookie"} & {*parts}
        whole_line = header and not _JSON_CONSTANT.match(text, start)
        return _match_end(_REST_OF_LINE if whole_line else _JSON_WORD, text, start)
    if name["separator"] == ":" and {"password", "passphrase"} & {parts[-1]}:
        return _match_end(_REST_OF_LINE, text, start)  # The value can have spaces.
    if scheme := _SCHEME.match(text, start):
        start = scheme.end()
    return _match_end(_WORD, text, start)


def _match_end(pattern: re.Pattern[str], text: str, start: int) -> int:
    match = pattern.match(text, start)
    assert match is not None
    return match.end()


def _quoted_end(text: str, opening: re.Match[str]) -> int:
    """The end of a quoted value. Without a closing quote, the value ends with the line."""

    start = opening.end()
    if not opening["escape"] and len(opening["quote"]) == 1:
        closed = _QUOTED_TEXT[opening["quote"]].match(text, start)
        return closed.end() if closed else _match_end(_REST_OF_LINE, text, start)
    line_break = "" if len(opening["quote"]) == 3 else r"|[\r\n]"
    closing = re.compile(re.escape(opening["mark"]) + line_break).search(text, start)
    if closing is None:
        return _match_end(_REST_OF_LINE, text, start) if not line_break else len(text)
    return closing.start() if closing[0] in "\r\n" else closing.end()


def _brackets_end(text: str, start: int) -> int:
    """The end of a list, a tuple, or an object. An open one ends with the line."""

    depth = 0
    for token in _BRACKETS.finditer(text, start):
        if token["escaped"]:  # The strings of escaped JSON can hold brackets too.
            return _match_end(_REST_OF_LINE, text, token.end())
        if token["end"] is not None:
            return token.start()
        depth += (token["open"] is not None) - (token["close"] is not None)
        if depth == 0:
            return token.end()
    return len(text)


class RuntimeControlService:
    """Application-runtime facade with workspace and filesystem boundaries."""

    def __init__(
        self,
        *,
        enable_control: bool = False,
        project_root: Path | str | None = None,
        list_apps_fn: Callable[[], dict[str, str]] | None = None,
        list_apps: Callable[[], dict[str, str]] | None = None,
        list_instances: Callable[[], Iterable[dict[str, Any]]] | None = None,
        client_factory: Callable[[str], Any] | None = None,
        observer_factory: Callable[[str], Any] | None = None,
        stop_runtime: Callable[..., dict[str, Any]] = stop_application_runtime,
        runtime_home_factory: Callable[[str], Path] = runtime_home,
        list_workspace_apps: Callable[[], Iterable[Mapping[str, object]]] | None = None,
        workspace_start: Callable[[dict[str, object]], dict[str, Any]] | None = None,
    ) -> None:
        self.enable_control = enable_control
        self.project_root = Path(project_root or Path.cwd()).expanduser().resolve()
        self._list_apps = list_apps_fn or list_apps or registry_list_apps
        self._list_instances = list_instances or iter_runtime_instances
        self._client_factory = client_factory or (
            lambda name: ApplicationRuntimeClient(app_name=name, workspace=self.project_root)
        )
        self._observer_factory = observer_factory or (
            self._client_factory
            if client_factory is not None
            else lambda name: ApplicationRuntimeClient.for_observation(
                app_name=name, workspace=self.project_root
            )
        )
        self._stop_runtime = stop_runtime
        self._runtime_home = runtime_home_factory
        self._list_workspace_apps = list_workspace_apps or (lambda: ())
        self._workspace_start = workspace_start or _start_workspace_runtime

    def apps(self) -> dict[str, Any]:
        installed = self._installed()
        workspace = self._workspace_applications()
        instances = self._sanitized_instances()
        workspace_names = set(workspace)
        known = sorted(
            set(installed) | workspace_names | {str(item.get("app_name")) for item in instances}
        )
        launchable = sorted(
            {name for name in installed if name not in workspace}
            | {
                name
                for name, items in workspace.items()
                if len(items) == 1 and name not in installed
            }
        )
        return {
            "control_enabled": self.enable_control,
            "installed": sorted(installed),
            "known": known,
            "launchable": launchable,
            "workspace": sorted(workspace_names),
        }

    def instances(
        self,
        *,
        page: int = 1,
        per_page: int = 50,
        query: str | None = None,
    ) -> dict[str, Any]:
        self._check_pagination(page, per_page)
        # A process that crashed leaves its record behind.
        items = self._sanitized_instances(running=True)
        if query:
            needle = query.casefold()
            items = [
                item
                for item in items
                if needle in " ".join(str(value) for value in item.values()).casefold()
            ]
        total = len(items)
        pages = (total + per_page - 1) // per_page
        start = (page - 1) * per_page
        return {
            "items": items[start : start + per_page],
            "pagination": {
                "total": total,
                "page": page,
                "per_page": per_page,
                "pages": pages,
                "has_next": page < pages,
                "has_previous": page > 1,
            },
        }

    def status(self, app_name: str) -> dict[str, Any]:
        self._require_known(app_name)
        try:
            disabled = self._disabled(app_name)
            with self._project_profile(app_name):
                observation = self._observer_factory(app_name).observe(timeout_seconds=5.0)
        except (RuntimeError, OSError) as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        observed_status = getattr(observation, "status", None)
        status = observed_status.value if isinstance(observed_status, RuntimeStatus) else None
        if not isinstance(status, str):
            status = str(status or "unknown")
        return self._safe_result(
            {
                "application": app_name,
                "status": status,
                "disabled": None if disabled is None else disabled.as_payload(),
                "runtime_id": getattr(observation, "runtime_id", None),
                "pid": getattr(observation, "pid", None),
                "process_started_at": getattr(observation, "process_started_at", None),
                "lock_held": bool(getattr(observation, "lock_held", False)),
                "lock_owner_pid": getattr(observation, "lock_owner_pid", None),
                "endpoint_available": bool(getattr(observation, "endpoint_available", False)),
                "last_error": getattr(observation, "last_error", None),
                "readiness": getattr(observation, "readiness", None),
            }
        )

    def start(self, app_name: str) -> dict[str, Any]:
        self._require_control_enabled()
        target = self._launch_target(app_name)
        self._refuse_disabled(app_name)
        return self._start(app_name, target=target)

    def stop(self, app_name: str, *, timeout_seconds: float = 30) -> dict[str, Any]:
        self._require_control_enabled()
        self._require_known(app_name)
        self._check_timeout(timeout_seconds)
        try:
            with self._project_profile(app_name):
                result = self._stop_runtime(
                    app_name,
                    timeout_seconds=timeout_seconds,
                    client=self._observer_factory(app_name),
                )
        except (RuntimeError, OSError) as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        return self._safe_result(result)

    def restart(self, app_name: str, *, timeout_seconds: float = 30) -> dict[str, Any]:
        self._require_control_enabled()
        target = self._launch_target(app_name)
        self._check_timeout(timeout_seconds)
        # Refuse before the stop: a restart must not end as a stop.
        self._refuse_disabled(app_name)
        try:
            with self._project_profile(app_name):
                stopped = self._stop_runtime(
                    app_name,
                    timeout_seconds=timeout_seconds,
                    client=self._observer_factory(app_name),
                )
        except (RuntimeError, OSError) as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        started = self._start(app_name, target=target)
        return self._safe_result({"application": app_name, "stopped": stopped, "started": started})

    def logs(
        self,
        app_name: str,
        *,
        limit: int = 200,
        cursor: str | None = None,
        query: str | None = None,
        level: str | None = None,
        since: str | None = None,
        until: str | None = None,
        request_id: str | None = None,
        logger: str | None = None,
        runtime_generation: str | None = None,
        project_id: str | None = None,
        project_key: str | None = None,
    ) -> dict[str, Any]:
        self._require_known(app_name)
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= _MAX_LOG_RECORDS
        ):
            raise ValueError("limit must be between 1 and 500")
        filters = _log_filters(
            query=query,
            level=level,
            since=since,
            until=until,
            request_id=request_id,
            logger=logger,
            runtime_generation=runtime_generation,
            project_id=project_id,
            project_key=project_key,
        )
        path = service_log_file(self._home(app_name))
        try:
            if cursor is None:
                raw, snapshot = _read_log_snapshot(path, max_bytes=_MAX_LOG_BYTES)
                position = None
            else:
                payload = _decode_cursor(cursor)
                if payload["filters"] != filters:
                    raise ValueError("cursor does not match log filters")
                raw, snapshot = _read_log_snapshot(path, snapshot=payload["snapshot"])
                if snapshot["digest"] != payload["snapshot"]["digest"]:
                    raise ValueError("cursor snapshot is no longer available")
                position = payload["position"]
        except FileNotFoundError:
            return {
                "application": app_name,
                "missing": True,
                "records": [],
                "stream": {
                    "has_more": False,
                    "next_cursor": None,
                    "snapshot": None,
                    "schema": "runtime-log.v1",
                    "source": "service.log",
                    "scanned_records": 0,
                    "scan_truncated": False,
                    "returned_records": 0,
                },
            }
        except (OSError, RuntimeError) as exc:
            raise RuntimeUnavailable(f"Could not read runtime log: {exc}") from exc
        lines = raw.decode("utf-8", errors="replace").splitlines()
        scan_truncated = len(lines) > _MAX_SCANNED_RECORDS
        scanned_lines = lines[-_MAX_SCANNED_RECORDS:]
        records = [_parse_log_line(line) for line in scanned_lines]
        for index, record in enumerate(records):
            record["record_id"] = f"{snapshot['digest'][:16]}:{index}"
        scanned_count = len(records)
        records = [record for record in records if _matches_log(record, filters)]
        end = len(records) if position is None else min(position, len(records))
        start = max(0, end - limit)
        selected = records[start:end]
        next_cursor = (
            _encode_cursor(
                {"version": 1, "filters": filters, "position": start, "snapshot": snapshot}
            )
            if start
            else None
        )
        return {
            "application": app_name,
            "missing": False,
            "records": selected,
            "stream": {
                "has_more": next_cursor is not None,
                "next_cursor": next_cursor,
                "snapshot": {
                    "id": snapshot["digest"][:16],
                    "bytes": len(raw),
                    "bounded": True,
                    "truncated": snapshot["start"] > 0,
                },
                "schema": "runtime-log.v1",
                "source": "service.log",
                "scanned_records": scanned_count,
                "scan_truncated": scan_truncated,
                "returned_records": len(selected),
            },
        }

    def debug(self, app_name: str) -> dict[str, Any]:
        self._require_known(app_name)
        path = startup_error_file(self._home(app_name))
        startup_error: dict[str, str] | None = None
        try:
            raw = _read_private_tail(path, max_bytes=64 * 1024)
            payload = json.loads(raw.decode("utf-8"))
            message = payload.get("message") if isinstance(payload, dict) else None
            if isinstance(message, str):
                startup_error = {"message": redact(message)}
        except (
            FileNotFoundError,
            OSError,
            RuntimeError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ):
            pass
        try:
            status = self.status(app_name)
        except Exception as exc:
            status = {"application": app_name, "status": "unavailable", "error": redact(str(exc))}
        logs = self.logs(app_name, limit=100)
        instances = self.instances(query=app_name, per_page=100)
        return {
            "application": app_name,
            "status": status,
            "startup_error": startup_error,
            "logs": logs,
            "instances": instances["items"],
        }

    def _project_profile(self, app_name: str) -> AbstractContextManager[None]:
        """Select the runtime that ``_start_workspace_runtime`` starts with the project's Python.

        That process selects the profile of the project environment, not of this server.
        """
        workspace = self._workspace_applications().get(app_name, ())
        if len(workspace) != 1 or app_name in self._installed():
            return nullcontext()
        environment = Path(str(workspace[0]["project_root"])) / ".venv"
        return select_runtime_profile(app_name, environment_runtime_profile(app_name, environment))

    def _home(self, app_name: str) -> Path:
        with self._project_profile(app_name):
            return self._runtime_home(app_name)

    def _installed(self) -> dict[str, str]:
        try:
            apps = self._list_apps()
        except LookupError as exc:
            raise RuntimeAppNotLaunchable(str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            raise RuntimeUnavailable(f"Installed app registry is unavailable: {exc}") from exc
        if not isinstance(apps, dict):
            raise RuntimeUnavailable("Installed app registry returned invalid data")
        return {str(name): str(value) for name, value in apps.items()}

    def _require_known(self, app_name: str) -> None:
        if (
            app_name not in self._installed()
            and app_name not in self._workspace_applications()
            and not any(item.get("app_name") == app_name for item in self._sanitized_instances())
        ):
            raise RuntimeAppUnknown(f"Application '{app_name}' is not known")

    def _require_control_enabled(self) -> None:
        if not self.enable_control:
            raise RuntimeControlDisabled("Runtime control is disabled")

    def _launch_target(self, app_name: str) -> tuple[str, dict[str, object] | None]:
        installed = self._installed()
        workspace = self._workspace_applications().get(app_name, ())
        if app_name in installed and workspace:
            raise RuntimeAppNotLaunchable(
                f"Application '{app_name}' is declared by both the MCP environment and a "
                "trusted project"
            )
        if app_name in installed:
            return "installed", None
        if len(workspace) == 1:
            return "workspace", workspace[0]
        if len(workspace) > 1:
            raise RuntimeAppNotLaunchable(
                f"Application '{app_name}' is declared by more than one trusted project"
            )
        self._require_known(app_name)
        raise RuntimeAppNotLaunchable(
            f"Application '{app_name}' is known from runtime cache but has no trusted "
            "workspace entry point"
        )

    def _start(
        self,
        app_name: str,
        *,
        target: tuple[str, dict[str, object] | None],
    ) -> dict[str, Any]:
        source, descriptor = target
        try:
            if source == "installed":
                result = self._client_factory(app_name).ensure_running()
            else:
                assert descriptor is not None
                result = self._workspace_start(descriptor)
        except StackemicError:
            raise
        except ApplicationRuntimeDisabled as exc:
            raise RuntimeAppDisabled(str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        return self._safe_result({"application": app_name, **result})

    def _disabled(self, app_name: str) -> DisabledRuntime | None:
        with self._project_profile(app_name):
            return read_disabled_runtime(app_name, runtime_profile(app_name))

    def _refuse_disabled(self, app_name: str) -> None:
        try:
            disabled = self._disabled(app_name)
        except (RuntimeError, OSError) as exc:
            raise RuntimeUnavailable(str(exc)) from exc
        if disabled is not None:
            raise RuntimeAppDisabled(disabled.message())

    def _workspace_applications(self) -> dict[str, tuple[dict[str, object], ...]]:
        grouped: dict[str, list[dict[str, object]]] = {}
        for raw in self._list_workspace_apps():
            if not isinstance(raw, dict):
                continue
            app_name = raw.get("app_name")
            entry_point = raw.get("entry_point")
            project_id = raw.get("project_id")
            project_root = raw.get("project_root")
            if not all(
                isinstance(value, str) and value
                for value in (app_name, entry_point, project_id, project_root)
            ):
                continue
            grouped.setdefault(str(app_name), []).append(dict(raw))
        return {name: tuple(items) for name, items in grouped.items()}

    def _sanitized_instances(self, *, running: bool = False) -> list[dict[str, Any]]:
        """The newest record of each application, with ``running`` only of a live process."""

        result: dict[tuple[str, str, str], dict[str, Any]] = {}
        for raw in self._list_instances():
            if not isinstance(raw, dict):
                continue
            if running and not _process_is_alive(raw.get("pid")):
                continue
            safe = {key: raw[key] for key in _SAFE_INSTANCE_FIELDS if key in raw}
            project_root = str(raw.get("project_root") or "")
            if project_root:
                normalized_root = str(Path(project_root).expanduser().resolve())
                safe["project_id"] = (
                    "project_" + hashlib.sha256(normalized_root.encode("utf-8")).hexdigest()[:32]
                )
            identity = (
                str(safe.get("project_key") or ""),
                str(safe.get("app_name") or ""),
                normalized_root if project_root else "",
            )
            if not any(identity):
                continue
            previous = result.get(identity)
            if previous is None or str(safe.get("last_seen_at") or "") >= str(
                previous.get("last_seen_at") or ""
            ):
                result[identity] = safe
        return sorted(
            result.values(),
            key=lambda item: (
                str(item.get("app_name") or "").casefold(),
                str(item.get("project_key") or ""),
                str(item.get("instance_id") or ""),
            ),
        )

    @staticmethod
    def _check_pagination(page: int, per_page: int) -> None:
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("page must be at least 1")
        if isinstance(per_page, bool) or not isinstance(per_page, int) or not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")

    @staticmethod
    def _check_timeout(timeout_seconds: float) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be finite and positive")

    @staticmethod
    def _safe_result(value: Any) -> dict[str, Any]:
        safe = RuntimeControlService._safe_value(value)
        return safe if isinstance(safe, dict) else {"result": safe}

    @staticmethod
    def _safe_value(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                str(key): RuntimeControlService._safe_value(item)
                for key, item in value.items()
                if not _sensitive_key(key)
            }
        if isinstance(value, (list, tuple)):
            return [RuntimeControlService._safe_value(item) for item in value]
        if isinstance(value, str):
            return redact(value)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return redact(str(value))


def _sensitive_key(value: object) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(value).casefold()).strip("_")
    if normalized in {"origin", "environment"} or _is_secret_name(_name_parts(str(value))):
        return True
    return any(
        part in normalized
        for part in (
            "api_key",
            "authorization",
            "credential",
            "password",
            "private_key",
            "secret",
            "token",
        )
    )


def _log_filters(**values: str | None) -> dict[str, str | None]:
    for name, value in values.items():
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} must be a string")
        if isinstance(value, str) and len(value) > _MAX_FILTER_LENGTH:
            raise ValueError(f"{name} is too long")
    for name in ("since", "until"):
        if values[name] is not None:
            values[name] = _normalise_timestamp(values[name] or "")
    if (
        values["since"]
        and values["until"]
        and _parse_timestamp(values["since"]) > _parse_timestamp(values["until"])
    ):
        raise ValueError("since must not be later than until")
    return values


def _parse_timestamp(value: str) -> dt.datetime:
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError as exc:
        raise ValueError(f"invalid log timestamp: {value}") from exc


def _normalise_timestamp(value: str) -> str:
    return _parse_timestamp(value).isoformat()


def _parse_log_line(line: str) -> dict[str, Any]:
    try:
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise TypeError
        safe = RuntimeControlService._safe_value(payload)
    except (json.JSONDecodeError, TypeError, RecursionError):
        return {"timestamp": None, "level": "UNKNOWN", "message": redact(line), "format": "text"}
    if not isinstance(safe, dict):
        return {"timestamp": None, "level": "UNKNOWN", "message": redact(line), "format": "text"}
    timestamp = safe.get(
        "timestamp", safe.get("time", safe.get("ts", safe.get("created_at", safe.get("asctime"))))
    )
    normalized_timestamp = None
    if isinstance(timestamp, str):
        try:
            normalized_timestamp = _normalise_timestamp(timestamp)
        except ValueError:
            normalized_timestamp = timestamp
    message = safe.get("message", safe.get("msg"))
    record = dict(safe)
    record.update(
        {
            "timestamp": normalized_timestamp,
            "level": str(safe.get("level") or "UNKNOWN"),
            "message": message if isinstance(message, str) else redact(line),
            "format": "json",
        }
    )
    for canonical, aliases in {
        "logger": ("logger", "name"),
        "request_id": ("request_id",),
        "runtime_generation": ("runtime_generation", "generation", "runtime_id"),
        "project_id": ("project_id",),
        "project_key": ("project_key",),
        "app_name": ("app_name", "application"),
    }.items():
        if canonical not in record:
            for alias in aliases:
                if isinstance(safe.get(alias), str):
                    record[canonical] = safe[alias]
                    break
    return record


def _matches_log(record: dict[str, Any], filters: dict[str, str | None]) -> bool:
    for field in (
        "level",
        "request_id",
        "logger",
        "runtime_generation",
        "project_id",
        "project_key",
    ):
        expected = filters[field]
        if expected is not None and str(record.get(field, "")).casefold() != expected.casefold():
            return False
    timestamp = record.get("timestamp")
    try:
        if filters["since"] and (
            not isinstance(timestamp, str)
            or _parse_timestamp(timestamp) < _parse_timestamp(filters["since"])
        ):
            return False
        if filters["until"] and (
            not isinstance(timestamp, str)
            or _parse_timestamp(timestamp) > _parse_timestamp(filters["until"])
        ):
            return False
    except (TypeError, ValueError):
        return False
    query = filters["query"]
    return query is None or query.casefold() in json.dumps(record, sort_keys=True).casefold()


def _encode_cursor(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(_CURSOR_SECRET, body, hashlib.sha256).digest()[:16]
    encoded_body = base64.urlsafe_b64encode(body).decode("ascii").rstrip("=")
    encoded_signature = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return f"{encoded_body}.{encoded_signature}"


def _decode_cursor(cursor: str) -> dict[str, Any]:
    try:
        if not isinstance(cursor, str) or len(cursor) > _MAX_CURSOR_LENGTH:
            raise ValueError
        encoded_body, encoded_signature = cursor.split(".", 1)
        body = base64.urlsafe_b64decode(
            (encoded_body + "=" * (-len(encoded_body) % 4)).encode("ascii")
        )
        signature = base64.urlsafe_b64decode(
            (encoded_signature + "=" * (-len(encoded_signature) % 4)).encode("ascii")
        )
        if not hmac.compare_digest(
            signature, hmac.new(_CURSOR_SECRET, body, hashlib.sha256).digest()[:16]
        ):
            raise ValueError
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError
        filters = payload["filters"]
        if not isinstance(filters, dict) or set(filters) != {
            "query",
            "level",
            "since",
            "until",
            "request_id",
            "logger",
            "runtime_generation",
            "project_id",
            "project_key",
        }:
            raise ValueError
        for value in filters.values():
            if value is not None and (
                not isinstance(value, str) or len(value) > _MAX_FILTER_LENGTH
            ):
                raise ValueError
        snapshot = payload["snapshot"]
        if (
            not isinstance(payload["position"], int)
            or isinstance(payload["position"], bool)
            or payload["position"] < 1
            or payload["position"] > _MAX_SCANNED_RECORDS
        ):
            raise ValueError
        if not isinstance(snapshot, dict) or not all(
            key in snapshot for key in ("dev", "ino", "size", "start", "digest")
        ):
            raise ValueError
        if (
            any(
                not isinstance(snapshot[key], int)
                or isinstance(snapshot[key], bool)
                or snapshot[key] < 0
                for key in ("dev", "ino", "size", "start")
            )
            or snapshot["start"] > snapshot["size"]
            or snapshot["size"] - snapshot["start"] > _MAX_LOG_BYTES
            or not isinstance(snapshot["digest"], str)
            or len(snapshot["digest"]) != 64
            or any(character not in "0123456789abcdef" for character in snapshot["digest"])
        ):
            raise ValueError
        return payload
    except (
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        binascii.Error,
    ) as exc:
        raise ValueError("invalid cursor") from exc


def _read_log_snapshot(
    path: Path,
    *,
    max_bytes: int | None = None,
    snapshot: dict[str, Any] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    align_first_line = snapshot is None
    try:
        initial = path.lstat()
    except FileNotFoundError:
        raise
    if stat.S_ISLNK(initial.st_mode):
        raise RuntimeError("The runtime log must not be a symbolic link.")
    if not stat.S_ISREG(initial.st_mode):
        raise RuntimeError("The runtime log must be a regular file.")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        current = os.fstat(descriptor)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_dev != initial.st_dev
            or current.st_ino != initial.st_ino
        ):
            raise RuntimeError("The runtime log changed while it was opened.")
        if hasattr(os, "getuid") and current.st_uid != os.getuid():
            raise RuntimeError("The runtime log must be owned by this user.")
        if os.name != "nt" and current.st_mode & 0o077:
            raise RuntimeError("The runtime log must not be accessible by other users.")
        if snapshot is None:
            size = current.st_size
            start = max(0, size - (max_bytes or size))
        else:
            size = int(snapshot["size"])
            start = int(snapshot["start"])
            if (
                current.st_size < size
                or current.st_dev != snapshot["dev"]
                or current.st_ino != snapshot["ino"]
            ):
                raise ValueError("The runtime log snapshot is no longer available.")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            stream.seek(start)
            payload = stream.read(size - start)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if align_first_line and start and b"\n" in payload:
        start += payload.index(b"\n") + 1
        payload = payload.split(b"\n", 1)[1]
    return payload, {
        "dev": current.st_dev,
        "ino": current.st_ino,
        "size": size,
        "start": start,
        "digest": hashlib.sha256(payload).hexdigest(),
    }


def _read_private_tail(path: Path, *, max_bytes: int) -> bytes:
    try:
        initial = path.lstat()
    except FileNotFoundError:
        raise
    if stat.S_ISLNK(initial.st_mode):
        raise RuntimeError("The runtime log must not be a symbolic link.")
    if not stat.S_ISREG(initial.st_mode):
        raise RuntimeError("The runtime log must be a regular file.")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        current = os.fstat(descriptor)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_dev != initial.st_dev
            or current.st_ino != initial.st_ino
        ):
            raise RuntimeError("The runtime log changed while it was opened.")
        if hasattr(os, "getuid") and current.st_uid != os.getuid():
            raise RuntimeError("The runtime log must be owned by this user.")
        if os.name != "nt" and current.st_mode & 0o077:
            raise RuntimeError("The runtime log must not be accessible by other users.")
        start = max(0, current.st_size - max_bytes)
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            stream.seek(start)
            payload = stream.read(max_bytes)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if start and b"\n" in payload:
        payload = payload.split(b"\n", 1)[1]
    return payload


__all__ = [
    "RuntimeAppNotLaunchable",
    "RuntimeAppUnknown",
    "RuntimeControlDisabled",
    "RuntimeControlService",
    "RuntimeUnavailable",
    "redact",
]
