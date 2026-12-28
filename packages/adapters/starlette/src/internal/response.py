"""Starlette response conversion for internal runtime surfaces."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk.internal_surface import InternalSurfaceResponse

try:
    from starlette.responses import JSONResponse
except ImportError:  # pragma: no cover
    JSONResponse = None  # type: ignore


def to_response(result: InternalSurfaceResponse, *, wrap_error: bool = False) -> Any:
    payload: Any = result.payload
    if wrap_error and result.status >= 400 and result.status != 304:
        payload = {"detail": payload}
    if JSONResponse is None:
        return (payload, result.status) if result.status != 200 else payload
    return JSONResponse(payload, status_code=result.status, headers=result.headers)


__all__ = ["to_response"]
