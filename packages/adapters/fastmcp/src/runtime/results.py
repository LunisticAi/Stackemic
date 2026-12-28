"""MCP result helpers for Stackemic FastMCP surfaces."""

from __future__ import annotations

from typing import Any

from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent


def adapter_error_payload(
    route_spec: Any,
    *,
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "code": code,
        "message": message,
        "http_method": getattr(route_spec, "http_method", None),
        "route": getattr(route_spec, "path", None),
        "method": getattr(route_spec, "method_name", None),
    }
    if details:
        detail["details"] = details
    return {"detail": detail}


def _detail(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    detail = payload.get("detail")
    return detail if isinstance(detail, dict) else {}


def error_message(method_name: str, status: int, payload: Any) -> str:
    detail = _detail(payload)
    code = str(detail.get("code") or "stackemic_error")
    message = str(detail.get("message") or payload)
    return f"{method_name} failed with status {int(status)}: {code}: {message}"


def structured_payload(payload: Any) -> dict[str, Any]:
    return payload if isinstance(payload, dict) else {"detail": payload}


def tool_error_result(route_spec: Any, *, status: int, payload: Any) -> CallToolResult:
    method_name = str(getattr(route_spec, "method_name", None) or "tool")
    body = structured_payload(payload)
    return CallToolResult(
        content=[TextContent(type="text", text=error_message(method_name, status, body))],
        structuredContent=body,
        isError=True,
        _meta={
            "stackemic": {
                "status": int(status),
                "error": True,
                "method": method_name,
            }
        },
    )


def resource_error(route_spec: Any, *, status: int, payload: Any) -> MCPError:
    method_name = str(getattr(route_spec, "method_name", None) or "resource")
    body = structured_payload(payload)
    return MCPError(
        code=-32000,
        message=error_message(method_name, status, body),
        data={
            "status": int(status),
            "payload": body,
            "method": method_name,
        },
    )
