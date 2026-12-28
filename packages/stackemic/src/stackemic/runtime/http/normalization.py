from __future__ import annotations

from typing import Any, Dict, Iterable, Tuple, Type

from .middleware import normalize_middlewares
from .request_logging import RequestIdMiddleware, RequestLoggingMiddleware


def bootstrap_middleware_state(
    instance: Any,
    *,
    middlewares: Iterable[Tuple[Type[Any], Dict[str, Any]]] | None,
) -> None:
    instance.middlewares.extend(
        normalize_middlewares(instance._plugin_manager.middlewares(instance))
    )
    user_middlewares = [
        entry
        for entry in normalize_middlewares(middlewares)
        if entry[0] not in {RequestIdMiddleware, RequestLoggingMiddleware}
    ]
    instance.middlewares.extend(user_middlewares)
    instance.handler_wrappers = list(instance._plugin_manager.handler_wrappers(instance))
    instance.exception_handlers = instance._plugin_manager.exception_handlers(instance)


__all__ = ["bootstrap_middleware_state"]
