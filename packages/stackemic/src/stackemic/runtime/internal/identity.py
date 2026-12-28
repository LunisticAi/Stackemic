from __future__ import annotations

import inspect
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Iterable, Mapping, Type
from urllib.parse import urlparse

from stackemic.runtime.codegen.catalog.runtime_registry import validate_loopback_origin

LOGGER = logging.getLogger(__name__)
_MARKERS = ("pyproject.toml", "package.json", ".git")
_FRAMEWORK_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


def _resolve_path(value: str | os.PathLike[str] | None) -> Path | None:
    if value is None:
        return None
    try:
        return Path(value).expanduser().resolve()
    except (TypeError, OSError):
        try:
            return Path(value).expanduser().absolute()
        except (TypeError, OSError):
            return None


def _find_marker_root(start: Path) -> Path | None:
    current = start if start.is_dir() else start.parent
    for candidate in [current, *current.parents]:
        for marker in _MARKERS:
            if (candidate / marker).exists():
                return candidate.resolve()
    return None


def _path_from_file(value: str | None) -> Path | None:
    if not value:
        return None
    return _resolve_path(value)


def _is_framework_path(candidate: Path) -> bool:
    try:
        return candidate.is_relative_to(_FRAMEWORK_PACKAGE_ROOT)
    except (AttributeError, ValueError, TypeError):
        return False


def _stack_callsite_files() -> Iterable[Path]:
    for frame_info in inspect.stack()[2:]:
        path = _path_from_file(frame_info.filename)
        if path is not None and path.exists():
            yield path


def _stack_module_files(stacks: Iterable[Type]) -> Iterable[Path]:
    for stack_cls in stacks:
        if not isinstance(stack_cls, type):
            continue
        # A stack that Stackemic creates, or a packaged one, says nothing about the project.
        if stack_cls.__module__.partition(".")[0] == "stackemic":
            continue
        source = inspect.getsourcefile(stack_cls)
        path = _path_from_file(source)
        if path is not None and path.exists():
            yield path
            continue
        module = inspect.getmodule(stack_cls)
        module_file = _path_from_file(getattr(module, "__file__", None))
        if module_file is not None and module_file.exists():
            yield module_file


def _infer_project_root_from_callstack() -> Path | None:
    """Return the project of the file that builds the application.

    The frames after it belong to the launcher. A server and its workers have
    different launchers, and they must find the same root.
    """

    for candidate in _stack_callsite_files():
        if not _is_framework_path(candidate):
            return _find_marker_root(candidate)
    return None


def _infer_project_root_from_stacks(stacks: Iterable[Type]) -> Path | None:
    roots: list[Path] = []
    seen_roots: set[str] = set()
    for candidate in _stack_module_files(stacks):
        marker_root = _find_marker_root(candidate)
        if marker_root is None:
            continue
        root_key = str(marker_root)
        if root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        roots.append(marker_root)

    if not roots:
        return None
    if len(roots) == 1:
        return roots[0]

    try:
        common_root = Path(os.path.commonpath([str(root) for root in roots]))
    except (TypeError, ValueError, OSError):
        common_root = roots[0]
    resolved_common_root = _find_marker_root(common_root)
    if resolved_common_root is not None:
        return resolved_common_root
    return roots[0]


def resolve_runtime_project_root(
    value: str | os.PathLike[str] | None,
    *,
    stacks: Iterable[Type],
) -> Path:
    explicit_root = _resolve_path(value)
    if explicit_root is not None:
        return explicit_root

    inferred_root = _infer_project_root_from_callstack()
    if inferred_root is not None:
        return inferred_root

    inferred_root = _infer_project_root_from_stacks(stacks)
    if inferred_root is not None:
        return inferred_root

    cwd_root = _find_marker_root(Path.cwd().resolve())
    if cwd_root is not None:
        return cwd_root

    return Path.cwd().resolve()


def _format_loopback_origin(host: str, port: int) -> str | None:
    normalized_host = str(host).strip().lower()
    if normalized_host == "::1":
        candidate = f"http://[::1]:{port}"
    else:
        candidate = f"http://{normalized_host}:{port}"
    return validate_loopback_origin(candidate)


def _select_loopback_origin(listeners: Iterable[tuple[str, int]]) -> str | None:
    candidates: list[tuple[int, int, str]] = []
    for host, port in listeners:
        origin = _format_loopback_origin(host, port)
        if origin is None:
            continue

        host_priority = {
            "127.0.0.1": 0,
            "localhost": 1,
            "::1": 2,
        }
        host = origin.split("://", 1)[1].rsplit(":", 1)[0].strip("[]")
        candidates.append((port, host_priority.get(host, 99), origin))

    if not candidates:
        return None

    ports = {port for port, _priority, _origin in candidates}
    if len(ports) != 1:
        return None

    return sorted(candidates, key=lambda item: (item[1], item[2]))[0][2]


def _iter_process_listener_addresses() -> Iterable[tuple[str, int]]:
    try:
        import psutil  # type: ignore

        process = psutil.Process(os.getpid())
        resolver = getattr(process, "net_connections", None) or getattr(
            process, "connections", None
        )
        if callable(resolver):
            for connection in resolver(kind="inet"):
                status = getattr(connection, "status", "")
                if status != getattr(psutil, "CONN_LISTEN", "LISTEN"):
                    continue
                local = getattr(connection, "laddr", None)
                host = getattr(local, "ip", None)
                port = getattr(local, "port", None)
                if isinstance(host, str) and isinstance(port, int):
                    yield host, port
                    continue
                if isinstance(local, tuple) and len(local) >= 2:
                    tuple_host, tuple_port = local[0], local[1]
                    if isinstance(tuple_host, str) and isinstance(tuple_port, int):
                        yield tuple_host, tuple_port
            return
    except (ImportError, AttributeError, OSError, RuntimeError):
        LOGGER.debug("psutil listener discovery failed", exc_info=True)

    try:
        result = subprocess.run(
            [
                "lsof",
                "-a",
                "-p",
                str(os.getpid()),
                "-nP",
                "-iTCP",
                "-sTCP:LISTEN",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired, ValueError):
        LOGGER.debug("lsof listener discovery failed", exc_info=True)
        return

    if result.returncode != 0:
        return

    pattern = re.compile(r"TCP\s+(\S+)\s+\(LISTEN\)")
    for line in result.stdout.splitlines():
        match = pattern.search(line)
        if not match:
            continue
        address = match.group(1)
        if address.startswith("["):
            host, _separator, port_str = address.rpartition("]:")
            host = f"{host}]"
        else:
            host, _separator, port_str = address.rpartition(":")
        if not host or not port_str.isdigit():
            continue
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        yield host, int(port_str)


def detect_process_loopback_origin() -> str | None:
    return _select_loopback_origin(_iter_process_listener_addresses())


_IPV4_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "0.0.0.0", "::"})
_IPV6_LOOPBACK_HOSTS = frozenset({"::1", "::"})


def process_listens_on_origin(origin: str | None) -> bool:
    """Return True when this process has a listening socket that serves ``origin``.

    A runtime registration names an origin that DevTools connects to. Only a
    process with a bound socket on that port can answer, so a lifespan that runs
    inside an in-process test client must not register.
    """

    validated = validate_runtime_origin(origin)
    if validated is None:
        return False
    parsed = urlparse(validated)
    host, port = parsed.hostname, parsed.port
    if host == "localhost":
        accepted = _IPV4_LOOPBACK_HOSTS | _IPV6_LOOPBACK_HOSTS
    elif host == "::1":
        accepted = _IPV6_LOOPBACK_HOSTS
    else:
        accepted = _IPV4_LOOPBACK_HOSTS
    for listener_host, listener_port in _iter_process_listener_addresses():
        if listener_port == port and str(listener_host).strip().lower() in accepted:
            return True
    return False


def validate_runtime_origin(origin: str | None) -> str | None:
    normalized = str(origin or "").strip()
    if not normalized:
        return None
    return validate_loopback_origin(normalized)


def resolve_runtime_origin(
    value: str | None,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    validated = validate_runtime_origin(value)
    if validated is not None:
        return validated
    source_env = env if env is not None else os.environ
    validated_env = validate_runtime_origin(source_env.get("STACKEMIC_DEVTOOLS_ORIGIN"))
    if validated_env is not None:
        return validated_env
    return detect_process_loopback_origin()
