from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple, Type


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


__all__ = [
    "apply_exception_handlers",
    "apply_middlewares",
    "normalize_middlewares",
]
