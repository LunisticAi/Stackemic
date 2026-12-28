"""The workspace-roots round of the 2026-07-28 protocol stays invisible to tools."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, Context, FastMCP
from fastmcp.server.middleware import Middleware
from fastmcp.server.middleware.caching import ResponseCachingMiddleware
from fastmcp.server.transforms import Namespace
from mcp_types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.tooling.testing.helpers import testing_database_for

MODERN = "2026-07-28"


class WorkspaceProbe(Stack(BaseModel)):
    __tablename__ = "fastmcp_input_round_probes"

    @GET("workspace", auth=False)
    async def workspace(self) -> dict[str, Any]:
        return {"path": self.plugins.mcp.session.workspace_path}


class Recorder(Middleware):
    """Record what a user middleware sees of each round."""

    def __init__(self) -> None:
        self.messages = 0
        self.rounds: list[list[str] | None] = []

    async def on_message(self, context: Any, call_next: Any) -> Any:
        if context.method == "tools/call":
            self.messages += 1
        return await call_next(context)

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        self.rounds.append(_keys(context.message.input_responses))
        return await call_next(context)


def _keys(responses: Any) -> list[str] | None:
    return None if responses is None else sorted(responses)


def _managed(**options: Any) -> Any:
    app = Stackemic(
        "input-rounds",
        stacks=[WorkspaceProbe],
        database=testing_database_for([WorkspaceProbe]),
        adapters=[FastMCPAdapter()],
    )
    return app.fastmcp.server(
        "rounds",
        endpoints={"WorkspaceProbe.workspace": {"name": "workspace"}},
        access="public",
        transports=("in-process",),
        **options,
    )


def _plain(**options: Any) -> FastMCP:
    return FastMCP("plain", **options)


def _question(message: str) -> ElicitRequest:
    return ElicitRequest(
        params=ElicitRequestFormParams(
            message=message, requested_schema={"type": "object", "properties": {}}
        )
    )


def _add_guard(server: Any) -> list[tuple[list[str] | None, str | None]]:
    """Add a native tool that asks two questions before it acts."""
    seen: list[tuple[list[str] | None, str | None]] = []

    @server.tool
    async def delete(ctx: Context) -> Any:
        responses, state = ctx.input_responses, ctx.request_state
        seen.append((_keys(responses), state))
        if responses is None:
            return InputRequiredResult(
                input_requests={"first": _question("first?")}, request_state="asked-first"
            )
        if state == "asked-first":
            return InputRequiredResult(
                input_requests={"second": _question("second?")}, request_state="asked-second"
            )
        return "DELETED"

    return seen


def _client(server: Any, asked: list[str], *, roots: list[str] | None) -> Client:
    async def answer(message: str, *_: Any) -> dict[str, Any]:
        asked.append(message)
        return {}

    options = {} if roots is None else {"roots": roots}
    return Client(server, mode=MODERN, elicitation_handler=answer, **options)


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_plain, _managed])
@pytest.mark.parametrize("roots", [None, ["file:///tmp"]])
async def test_a_guard_tool_asks_the_user_when_the_client_declares_roots(
    build: Callable[..., Any], roots: list[str] | None
) -> None:
    outer, inner = Recorder(), Recorder()
    server = build(middleware=[outer])
    server.add_middleware(inner)
    seen = _add_guard(server)
    asked: list[str] = []

    async with _client(server, asked, roots=roots) as client:
        result = await client.call_tool("delete", {})

    assert asked == ["first?", "second?"]
    assert result.content[0].text == "DELETED"
    assert seen == [(None, None), (["first"], "asked-first"), (["second"], "asked-second")]
    for recorder in (outer, inner):
        assert recorder.rounds == [None, ["first"], ["second"]]
        assert recorder.messages == 3


@pytest.mark.asyncio
async def test_a_managed_tool_gets_its_roots_and_middleware_sees_one_call(tmp_path: Path) -> None:
    outer, inner = Recorder(), Recorder()
    server = _managed(middleware=[outer])
    server.add_middleware(inner)

    async with _client(server, [], roots=[tmp_path.as_uri()]) as client:
        result = await client.call_tool("workspace", {})

    assert result.structured_content == {"path": str(tmp_path.resolve())}
    for recorder in (outer, inner):
        assert recorder.rounds == [None]
        assert recorder.messages == 1


@pytest.mark.asyncio
async def test_response_caching_hits_when_the_client_declares_roots(tmp_path: Path) -> None:
    inner = Recorder()
    server = _managed(middleware=[ResponseCachingMiddleware()])
    server.add_middleware(inner)

    async with _client(server, [], roots=[tmp_path.as_uri()]) as client:
        first = await client.call_tool("workspace", {})
        second = await client.call_tool("workspace", {})

    assert first.structured_content == second.structured_content
    assert inner.rounds == [None]


class AskBeforeWorkspace(Middleware):
    """Ask one question around a managed tool, as an approval middleware does."""

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        if context.fastmcp_context.input_responses is None:
            from fastmcp.tools import InputRequiredToolResult

            return InputRequiredToolResult(
                InputRequiredResult(input_requests={"approve": _question("approve?")})
            )
        return await call_next(context)


@pytest.mark.asyncio
async def test_roots_are_available_in_each_later_round(tmp_path: Path) -> None:
    server = _managed(middleware=[AskBeforeWorkspace()])
    asked: list[str] = []

    async with _client(server, asked, roots=[tmp_path.as_uri()]) as client:
        result = await client.call_tool("workspace", {})

    assert asked == ["approve?"]
    assert result.structured_content == {"path": str(tmp_path.resolve())}


@pytest.mark.asyncio
async def test_a_renamed_managed_tool_still_gets_its_roots(tmp_path: Path) -> None:
    server = _managed()
    server.add_transform(Namespace("team"))

    async with _client(server, [], roots=[tmp_path.as_uri()]) as client:
        result = await client.call_tool("team_workspace", {})

    assert result.structured_content == {"path": str(tmp_path.resolve())}


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [_plain, _managed])
async def test_a_mounted_managed_server_still_gets_its_roots(
    tmp_path: Path, parent: Callable[..., Any]
) -> None:
    server = parent()
    server.mount(_managed(), namespace="child")

    async with _client(server, [], roots=[tmp_path.as_uri()]) as client:
        result = await client.call_tool("child_workspace", {})

    assert result.structured_content == {"path": str(tmp_path.resolve())}
