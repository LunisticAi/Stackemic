from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from stackemic.adapters.sdk import (
    RuntimeToolsConfig,
    normalize_runtime_mode,
    normalize_runtime_tools,
)
from stackemic.core.models.base import BaseModel
from stackemic.runtime.services.schema_management import (
    SchemaManagementConfig,
    resolve_schema_management_config,
)


def validate_runtime_limits(*, max_body_bytes: int, base_model: type[BaseModel]) -> None:
    if int(max_body_bytes) <= 0:
        raise ValueError("max_body_bytes must be > 0")
    if not isinstance(base_model, type) or not issubclass(base_model, BaseModel):
        raise TypeError("base_model must be a BaseModel subclass.")


def normalize_route_prefix(prefix: str) -> str:
    normalized = prefix.rstrip("/")
    if normalized and not normalized.startswith("/"):
        raise ValueError(f"prefix must start with '/', for example '/api'; got {prefix!r}")
    return normalized


def normalize_runtime_options(
    *,
    prefix: str,
    cors: Any,
    mode: str,
    runtime_tools: str | Mapping[str, Mapping[str, object]] | None,
    readiness_timeout_seconds: float,
    request_timeout_seconds: float,
    shutdown_timeout_seconds: float,
    sync_worker_limit: int,
) -> tuple[str, Any, str, RuntimeToolsConfig, float, float, float, int]:
    normalized_prefix = normalize_route_prefix(prefix)
    resolved_mode = normalize_runtime_mode(mode)
    runtime_tools_config = normalize_runtime_tools(runtime_tools, mode=resolved_mode)
    normalized_readiness_timeout = float(readiness_timeout_seconds)
    if normalized_readiness_timeout <= 0:
        raise ValueError("readiness_timeout_seconds must be > 0")
    normalized_request_timeout = float(request_timeout_seconds)
    if normalized_request_timeout <= 0:
        raise ValueError("request_timeout_seconds must be > 0")
    normalized_shutdown_timeout = float(shutdown_timeout_seconds)
    if normalized_shutdown_timeout <= 0:
        raise ValueError("shutdown_timeout_seconds must be > 0")
    normalized_sync_worker_limit = int(sync_worker_limit)
    if normalized_sync_worker_limit <= 0:
        raise ValueError("sync_worker_limit must be > 0")
    return (
        normalized_prefix,
        cors,
        resolved_mode,
        runtime_tools_config,
        normalized_readiness_timeout,
        normalized_request_timeout,
        normalized_shutdown_timeout,
        normalized_sync_worker_limit,
    )


def resolve_debug_errors(debug_errors: bool | None, *, mode: str) -> bool:
    if debug_errors is not None:
        return bool(debug_errors)
    return mode == "dev"


def normalize_schema_management_option(
    schema_management: SchemaManagementConfig | dict[str, Any] | None,
    *,
    runtime_mode: str,
) -> SchemaManagementConfig:
    return resolve_schema_management_config(
        schema_management,
        runtime_mode=runtime_mode,
    )


__all__ = [
    "normalize_schema_management_option",
    "resolve_debug_errors",
    "validate_runtime_limits",
    "normalize_runtime_options",
]
