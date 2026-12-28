"""Adapter-neutral request handler instrumentation contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol


@dataclass(frozen=True)
class HandlerWrapperContext:
    route_id: str
    route_path: str
    http_method: str
    endpoint_name: str
    application_id: str = "root"
    project_key: str = ""


class HandlerWrapper(Protocol):
    def __call__(
        self,
        handler: Callable[..., Awaitable[Any]],
        context: HandlerWrapperContext,
    ) -> Callable[..., Awaitable[Any]]: ...


def apply_handler_wrappers(
    handler: Callable[..., Awaitable[Any]],
    context: HandlerWrapperContext,
    wrappers: list[HandlerWrapper] | tuple[HandlerWrapper, ...] | None = None,
) -> Callable[..., Awaitable[Any]]:
    wrapped = handler
    for wrapper in tuple(wrappers or ()):
        wrapped = wrapper(wrapped, context)
    return wrapped


__all__ = ["HandlerWrapper", "HandlerWrapperContext", "apply_handler_wrappers"]
