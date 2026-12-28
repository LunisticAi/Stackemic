"""FastAPI metrics helpers."""

from __future__ import annotations

from typing import Any, Callable, Mapping


def install_metrics(app: Any, recorder: Callable[[Mapping[str, Any]], None]) -> None:
    @app.middleware("http")
    async def stackemic_metrics_middleware(request: Any, call_next: Any) -> Any:
        response = await call_next(request)
        recorder(
            {
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
            }
        )
        return response
