"""Workspace roots on the 2026-07-28 protocol, delivered by input requests.

The 2026-07-28 protocol has no server-to-client back-channel. A client answers
a server's roots request only inside a multi-round-trip leg (SEP-2322): the
tool returns an `InputRequiredResult` naming a `roots/list` request, and the
client retries the call with the answer in `input_responses`.

A tool can use the same rounds to ask the user a question, and reads
`input_responses is None` as "nothing was asked yet". The roots round therefore
stays between this middleware and the client: no tool and no other middleware
sees its request or its answer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

from fastmcp.server.dependencies import bind_request_context
from fastmcp.server.middleware import Middleware
from fastmcp.tools import InputRequiredToolResult
from mcp_types import (
    CLIENT_CAPABILITIES_META_KEY,
    InputRequiredResult,
    ListRootsRequest,
)

ROOTS_INPUT_KEY = "stackemic.roots"
_MODERN_PROTOCOL_VERSION = "2026-07-28"

_DELIVERED_ROOTS: ContextVar[tuple[Any, ...] | None] = ContextVar(
    "stackemic_delivered_roots",
    default=None,
)


def delivered_roots() -> tuple[Any, ...] | None:
    """Return the roots the client answered in this request's input round, if any."""
    return _DELIVERED_ROOTS.get()


class ModernRootsMiddleware(Middleware):
    """Ask a 2026-07-28 client for its roots and expose the answer to the call.

    Install it as the outermost middleware, so that the others see one call for
    each round that the tool itself needs. Only managed tools read the roots;
    ``is_managed`` keeps the extra round away from native tools.
    """

    def __init__(self, is_managed: Callable[[Any], bool]) -> None:
        self._is_managed = is_managed

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        fastmcp_context: Any = context.fastmcp_context
        request_context = getattr(fastmcp_context, "request_context", None)
        if request_context is None or not _is_modern(request_context):
            return await call_next(context)
        responses = fastmcp_context.input_responses
        if responses is not None and ROOTS_INPUT_KEY in responses:
            return await self._call_with_roots(context, call_next, request_context, responses)
        if (
            responses is None
            and fastmcp_context.request_state is None
            # A parent server that mounts this one can have the answer already.
            and delivered_roots() is None
            and _client_supports_roots(request_context)
            and await self._uses_roots(fastmcp_context.fastmcp, context.message.name)
        ):
            return InputRequiredToolResult(
                InputRequiredResult(input_requests={ROOTS_INPUT_KEY: ListRootsRequest()})
            )
        return await call_next(context)

    async def _uses_roots(self, server: Any, name: str) -> bool:
        tool = await server.get_tool(name)
        # A name that only the call resolves can still be a managed tool: ask for it too.
        return tool is None or self._is_managed(tool)

    async def _call_with_roots(
        self, context: Any, call_next: Any, request_context: Any, responses: Mapping[str, Any]
    ) -> Any:
        others = {key: value for key, value in responses.items() if key != ROOTS_INPUT_KEY}
        message = context.message.model_copy(update={"input_responses": others or None})
        token = _DELIVERED_ROOTS.set(_answered_roots(responses[ROOTS_INPUT_KEY]))
        try:
            with _bind_answers(request_context, others):
                result = await call_next(context.copy(message=message))
        finally:
            _DELIVERED_ROOTS.reset(token)
        if not isinstance(result, InputRequiredToolResult):
            return result
        # Each round is a separate request, so the next one must carry the roots again.
        question = result.input_required
        requests = {**(question.input_requests or {}), ROOTS_INPUT_KEY: ListRootsRequest()}
        return InputRequiredToolResult(question.model_copy(update={"input_requests": requests}))


def _bind_answers(request_context: Any, answers: Mapping[str, Any]) -> AbstractContextManager[Any]:
    """Bind the active request again with only the answers that belong to the tool."""
    request = request_context._srctx
    # The protocol model accepts the wire name and the field name.
    params = {
        key: value
        for key, value in request.params.items()
        if key not in {"inputResponses", "input_responses"}
    }
    if answers:
        params["inputResponses"] = answers
    bound: AbstractContextManager[Any] = bind_request_context(replace(request, params=params))
    return bound


def _is_modern(request_context: Any) -> bool:
    return str(getattr(request_context, "protocol_version", "") or "") >= _MODERN_PROTOCOL_VERSION


def _client_supports_roots(request_context: Any) -> bool:
    meta = getattr(request_context, "meta", None) or {}
    capabilities = meta.get(CLIENT_CAPABILITIES_META_KEY) if isinstance(meta, Mapping) else None
    if capabilities is None:
        return False
    roots = (
        capabilities.get("roots")
        if isinstance(capabilities, Mapping)
        else getattr(capabilities, "roots", None)
    )
    return roots is not None


def _answered_roots(answer: Any) -> tuple[Any, ...]:
    roots = answer.get("roots") if isinstance(answer, Mapping) else getattr(answer, "roots", None)
    return tuple(roots or ())
