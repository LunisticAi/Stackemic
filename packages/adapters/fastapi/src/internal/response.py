"""FastAPI response conversion for internal runtime surfaces."""

from __future__ import annotations

from fastapi.responses import JSONResponse
from stackemic.adapters.sdk.internal_surface import InternalSurfaceResponse


def to_response(result: InternalSurfaceResponse, *, wrap_error: bool = False) -> JSONResponse:
    payload = result.payload
    if wrap_error and result.status >= 400 and result.status != 304:
        payload = {"detail": payload}
    return JSONResponse(payload, status_code=result.status, headers=result.headers)


__all__ = ["to_response"]
