"""CLI result and error rendering."""

from __future__ import annotations

import json
from typing import Any

from stackemic.adapters.sdk import to_json_compatible


def _json_dumps(value: Any) -> str:
    return json.dumps(
        to_json_compatible(value),
        indent=2,
        default=str,
    )


def render_result(result: Any, *, output: str = "json") -> str:
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, (bytes, bytearray)):
        return result.decode("utf-8", errors="replace")
    if output == "ndjson":
        if isinstance(result, list):
            return "\n".join(_json_dumps(item) for item in result)
        return _json_dumps(result)
    return _json_dumps(result)


# These keys name the route, not the problem.
_ROUTE_KEYS = {"status", "http_method", "route", "method"}


def _adds_information(details: Any, summary: dict[str, Any]) -> bool:
    """Whether ``details`` tells more than the summary line."""
    detail = details.get("detail") if isinstance(details, dict) and len(details) == 1 else None
    if not isinstance(detail, dict):
        return True
    return any(summary.get(key) != value for key, value in detail.items() if key not in _ROUTE_KEYS)


def render_error(error: Exception) -> str:
    message = str(error) or type(error).__name__
    details = getattr(error, "details", None)
    if details is None:
        return f"Error: {message}"
    status = getattr(error, "status", None)
    code = getattr(error, "code", None)
    label = (
        f"Error [{code}, status {status}]" if code is not None and status is not None else "Error"
    )
    summary = f"{label}: {message}"
    return (
        f"{summary}\n{_json_dumps(details)}"
        if _adds_information(details, {"code": code, "message": message})
        else summary
    )


def render_success(message: str = "OK") -> str:
    return message


__all__ = ["render_error", "render_result", "render_success"]
