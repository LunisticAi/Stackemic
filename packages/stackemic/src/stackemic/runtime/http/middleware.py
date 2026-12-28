from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple, Type

from .cors import CORSMiddleware


def normalize_middlewares(
    middlewares: Optional[Iterable[Tuple[Type[Any], Dict[str, Any]]]],
) -> List[Tuple[Type[Any], Dict[str, Any]]]:
    if middlewares is None:
        return []

    normalized: List[Tuple[Type[Any], Dict[str, Any]]] = []
    for entry in middlewares:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise TypeError(
                "`middlewares` must be an iterable of (middleware_class, options_dict) tuples."
            )

        middleware_class, options = entry
        if not isinstance(middleware_class, type):
            raise TypeError("middleware_class must be a class.")
        if not isinstance(options, dict):
            raise TypeError("middleware options must be a dict.")
        normalized.append((middleware_class, dict(options)))

    return normalized


def apply_middlewares(instance: Any, app: Any) -> None:
    if not instance.middlewares:
        return
    if not hasattr(app, "add_middleware"):
        raise TypeError(
            f"Cannot apply middleware on {type(app).__name__}. "
            "Expected an application with add_middleware(...)."
        )

    for middleware_class, options in instance.middlewares:
        app.add_middleware(middleware_class, **options)


def apply_exception_handlers(instance: Any, app: Any) -> None:
    if not instance.exception_handlers:
        return
    if not hasattr(app, "add_exception_handler"):
        raise TypeError(
            f"Cannot apply exception handlers on {type(app).__name__}. "
            "Expected an application with add_exception_handler(...)."
        )
    for exc_type, handler in instance.exception_handlers.items():
        app.add_exception_handler(exc_type, handler)


# The request headers of the generated clients and of MCP clients.
_CORS_REQUEST_HEADERS = (
    "Authorization",
    "Content-Type",
    "X-Request-ID",
    "X-API-Key",
    "Idempotency-Key",
    "Last-Event-ID",
    "Mcp-Method",
    "Mcp-Name",
    "Mcp-Protocol-Version",
    "Mcp-Session-Id",
)
# The response headers that those clients read. A browser hides the others from a page.
_CORS_RESPONSE_HEADERS = (
    "Content-Disposition",
    "ETag",
    "Location",
    "Mcp-Session-Id",
    "Retry-After",
    "WWW-Authenticate",
    "X-Request-ID",
)


def apply_cors(instance: Any, app: Any) -> None:
    if instance.cors is False or instance.cors is None:
        return
    if not hasattr(app, "add_middleware"):
        return

    if not isinstance(instance.cors, dict):
        raise TypeError("cors must be False/None or a dict with explicit allow_origins")

    origins = instance.cors.get("allow_origins")
    if (
        not isinstance(origins, list)
        or not origins
        or any(str(origin) == "*" for origin in origins)
    ):
        raise ValueError("CORS allow_origins must be a non-empty list and cannot contain '*'")

    allow_credentials = bool(instance.cors.get("allow_credentials", False))
    allow_methods = instance.cors.get(
        "allow_methods",
        ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    allow_headers = instance.cors.get("allow_headers", _CORS_REQUEST_HEADERS)
    expose_headers = instance.cors.get("expose_headers", _CORS_RESPONSE_HEADERS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=allow_methods,
        allow_headers=allow_headers,
        expose_headers=expose_headers,
    )


__all__ = [
    "apply_cors",
    "apply_exception_handlers",
    "apply_middlewares",
    "normalize_middlewares",
]
