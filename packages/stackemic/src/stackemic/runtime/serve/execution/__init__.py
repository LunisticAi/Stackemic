from __future__ import annotations

from importlib import import_module
from typing import Any

from .context import (
    bind_endpoint_context,
    build_audit_context,
    build_endpoint_context,
    build_event_context,
)
from .payload import (
    merge_request_inputs,
    normalize_payload,
    resolve_max_body_bytes,
)
from .request import ExecutionRequest, TransportInputError
from .response import ExecutionFile, ExecutionResult, ExecutionStream

__all__ = [
    "ExecutionFile",
    "ExecutionRequest",
    "ExecutionResult",
    "ExecutionStream",
    "TransportInputError",
    "resolve_max_body_bytes",
    "normalize_payload",
    "merge_request_inputs",
    "build_event_context",
    "build_audit_context",
    "build_endpoint_context",
    "bind_endpoint_context",
]


def __getattr__(name: str) -> Any:  # pragma: no cover - lazy compatibility bridge
    if name in {
        "ExecutionSessionLease",
        "acquire_execution_session",
        "bind_execution_session",
        "clear_execution_session",
        "close_execution_session",
        "handle_commit",
    }:
        module = import_module(".lifecycle", __name__)
        return getattr(module, name)
    if name == "RouteExecutor":
        module = import_module(".executor", __name__)
        return getattr(module, name)
    raise AttributeError(f"module '{__name__}' has no attribute {name!r}")
