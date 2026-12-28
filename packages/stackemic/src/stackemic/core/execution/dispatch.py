"""Handler dispatch and response result contracts."""

from __future__ import annotations

import inspect
from typing import Any, Callable, Dict

from stackemic.core.session.proxy import Session


async def invoke_handler_direct(
    handler: Callable[..., Any],
    *,
    session: Any,
    payload: Dict[str, Any],
) -> Any:
    if session is None:
        result = handler(**payload)
        if inspect.isawaitable(result):
            return await result
        return result
    with Session.use(session):
        result = handler(**payload)
        if inspect.isawaitable(result):
            return await result
        return result


def invoke_handler_direct_sync(
    handler: Callable[..., Any],
    *,
    session: Any,
    payload: Dict[str, Any],
) -> Any:
    if session is None:
        return handler(**payload)
    with Session.use(session):
        return handler(**payload)
