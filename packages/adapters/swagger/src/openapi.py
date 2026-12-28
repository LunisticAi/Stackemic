"""OpenAPI helpers for the Swagger adapter."""

from __future__ import annotations

from typing import Any, Mapping


def openapi_payload_from_artifacts(
    payload: Mapping[str, Any],
    *,
    target_base_url: str | None,
    runtime_origin: str | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping) or "openapi" not in payload:
        raise KeyError("openapi")
    if not isinstance(payload["openapi"], str) or not str(payload["openapi"]).strip():
        raise TypeError("openapi document version must be a non-empty string")

    openapi: dict[str, Any] = dict(payload)

    base_servers = openapi.get("servers")
    explicit_origin = (
        str(target_base_url).strip()
        if isinstance(target_base_url, str) and str(target_base_url).strip()
        else None
    )
    fallback_origin = (
        str(runtime_origin).strip()
        if isinstance(runtime_origin, str) and str(runtime_origin).strip()
        else None
    )

    if explicit_origin:
        openapi["servers"] = [{"url": explicit_origin}]
    elif fallback_origin:
        openapi["servers"] = [{"url": fallback_origin}]
    elif isinstance(base_servers, list) and len(base_servers) > 0:
        openapi["servers"] = base_servers
    else:
        openapi["servers"] = [{"url": "/"}]

    return openapi
