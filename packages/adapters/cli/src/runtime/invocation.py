"""CLI command invocation runtime."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from stackemic.adapters.sdk import (
    ApplicationInvocationContext,
    ExecutionStream,
    ExecutionStreamError,
    run_application_operation,
)

from ..errors import CliInvocationError
from ..projection.mapping import CliRouteMapping
from ..request import build_request_from_route
from .rendering import render_result


async def invoke_command(
    *,
    mapping: CliRouteMapping,
    kwargs: dict[str, Any],
    ctx: Any | None = None,
    executor: Any | None = None,
    output: str | None = None,
    invocation_context: ApplicationInvocationContext | None = None,
) -> str:
    if ctx is None:
        if executor is None:
            raise TypeError("invoke_command requires ctx or executor.")
        ctx = SimpleNamespace(executor=executor)
    request = build_request_from_route(
        mapping.route_spec,
        kwargs,
        invocation_context=invocation_context,
    )
    request = replace(
        request,
        plugins={"cli": _cli_payload(mapping)},
        policy_overrides=dict(mapping.policy_overrides),
    )

    async def execute() -> str:
        result = await ctx.executor.execute(request)
        if isinstance(result, ExecutionStream):
            chunks: list[Any] = []
            try:
                async for value in result.chunks:
                    chunks.append(value)
            except ExecutionStreamError as failure:
                raise CliInvocationError(
                    f"Command {' '.join(mapping.command)} failed while streaming",
                    status=failure.status,
                    code=failure.code,
                    details=failure.payload,
                ) from None
            return render_result(chunks, output=output or mapping.output)
        if int(result.status) // 100 != 2:
            detail = result.data.get("detail") if isinstance(result.data, dict) else None
            detail = detail if isinstance(detail, dict) else {}
            raise CliInvocationError(
                str(
                    detail.get("message")
                    or f"Command {' '.join(mapping.command)} failed with status {result.status}"
                ),
                status=int(result.status),
                code=str(detail.get("code") or "command_failed"),
                details=result.data,
            )
        return render_result(result.data, output=output or mapping.output)

    return await run_application_operation(ctx, execute)


def invoke_command_sync(
    *,
    mapping: CliRouteMapping,
    kwargs: dict[str, Any],
    ctx: Any | None = None,
    executor: Any | None = None,
    output: str | None = None,
    invocation_context: ApplicationInvocationContext | None = None,
) -> str:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    coroutine = invoke_command(
        mapping=mapping,
        kwargs=kwargs,
        ctx=ctx,
        executor=executor,
        output=output,
        invocation_context=invocation_context,
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    context = copy_context()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stackemic-cli") as pool:
        return pool.submit(context.run, asyncio.run, coroutine).result()


def _cli_payload(mapping: CliRouteMapping) -> dict[str, Any]:
    return {
        "command": list(mapping.command),
        "group": mapping.group,
        "namespace": list(mapping.namespace),
        "auth": mapping.auth,
        "output": mapping.output,
        "description": mapping.description,
        "tags": list(mapping.tags),
    }


__all__ = ["invoke_command", "invoke_command_sync"]
