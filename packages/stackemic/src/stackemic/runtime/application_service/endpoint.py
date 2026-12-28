"""Private endpoint metadata and loopback socket ownership."""

from __future__ import annotations

import json
import math
import os
import secrets
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stackemic.security.files import read_private_file

from .paths import service_endpoint_file

_MAX_ENDPOINT_METADATA_BYTES = 4096


class RuntimeEndpointError(RuntimeError):
    def __init__(self, code: str, message: str, *, endpoint_state: str) -> None:
        super().__init__(message)
        self.code = code
        self.status = "failed"
        self.endpoint_state = endpoint_state
        self.evidence = {
            "endpoint_available": False,
            "endpoint_state": endpoint_state,
        }


@dataclass(frozen=True)
class RuntimeEndpoint:
    host: str
    port: int


@dataclass(frozen=True)
class RuntimeEndpointObservation:
    state: str
    available: bool
    endpoint: RuntimeEndpoint | None = None
    error: str | None = None


def _invalid(message: str, *, state: str) -> RuntimeEndpointError:
    return RuntimeEndpointError(
        "application_runtime_endpoint_metadata_invalid",
        message,
        endpoint_state=state,
    )


def read_runtime_endpoint(home: Path) -> RuntimeEndpoint | None:
    path = service_endpoint_file(home)
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _invalid("Runtime endpoint metadata is unavailable.", state="unsafe") from exc
    try:
        raw = read_private_file(
            path,
            max_bytes=_MAX_ENDPOINT_METADATA_BYTES,
            subject="application runtime endpoint metadata",
        )
    except RuntimeError as exc:
        raise _invalid(str(exc), state="unsafe") from exc
    try:
        payload: Any = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _invalid("Runtime endpoint metadata is malformed.", state="malformed") from exc
    host = payload.get("host") if isinstance(payload, dict) else None
    port = payload.get("port") if isinstance(payload, dict) else None
    if (set(payload) != {"host", "port"} if isinstance(payload, dict) else True) or (
        host != "127.0.0.1"
        or isinstance(port, bool)
        or not isinstance(port, int)
        or not 1 <= port <= 65535
    ):
        raise _invalid("Runtime endpoint metadata is malformed.", state="malformed")
    return RuntimeEndpoint(host=host, port=port)


def observe_runtime_endpoint(home: Path, *, timeout_seconds: float) -> RuntimeEndpointObservation:
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("Runtime endpoint timeout must be finite and positive.")
    endpoint = read_runtime_endpoint(home)
    if endpoint is None:
        return RuntimeEndpointObservation(state="missing", available=False)
    try:
        with socket.create_connection(
            (endpoint.host, endpoint.port),
            timeout=timeout_seconds,
        ):
            return RuntimeEndpointObservation(
                state="valid_reachable",
                available=True,
                endpoint=endpoint,
            )
    except OSError as exc:
        return RuntimeEndpointObservation(
            state="valid_closed",
            available=False,
            endpoint=endpoint,
            error=str(exc),
        )


def _write_runtime_endpoint(path: Path, endpoint: RuntimeEndpoint) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(
                json.dumps(
                    {"host": endpoint.host, "port": endpoint.port},
                    sort_keys=True,
                ).encode("utf-8")
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def _bind(port: int) -> socket.socket:
    bound = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    bound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        bound.bind(("127.0.0.1", port))
    except Exception:
        bound.close()
        raise
    return bound


def bind_runtime_endpoint(home: Path) -> socket.socket:
    endpoint = read_runtime_endpoint(home)
    requested_port = endpoint.port if endpoint is not None else 0
    try:
        bound = _bind(requested_port)
    except OSError:
        if requested_port == 0:
            raise RuntimeEndpointError(
                "application_runtime_endpoint_bind_failed",
                "Runtime endpoint could not bind a loopback port.",
                endpoint_state="valid_closed" if endpoint is not None else "missing",
            ) from None
        try:
            bound = _bind(0)
        except OSError as exc:
            raise RuntimeEndpointError(
                "application_runtime_endpoint_bind_failed",
                "Runtime endpoint could not bind a replacement loopback port.",
                endpoint_state="valid_reachable",
            ) from exc
    actual = RuntimeEndpoint(host="127.0.0.1", port=int(bound.getsockname()[1]))
    if endpoint != actual:
        try:
            _write_runtime_endpoint(service_endpoint_file(home), actual)
        except Exception:
            bound.close()
            raise
    return bound


__all__ = [
    "RuntimeEndpoint",
    "RuntimeEndpointError",
    "RuntimeEndpointObservation",
    "bind_runtime_endpoint",
    "observe_runtime_endpoint",
    "read_runtime_endpoint",
]
