"""Idempotent endpoints published as MCP tools take one key for each logical change."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.plugins.idempotency import Idempotency
from stackemic.tooling.testing.helpers import testing_database_for

MODES = {"modern": "2026-07-28", "legacy": "legacy"}


def _app(**server_options: Any) -> Stackemic:
    class Counter(Stack(BaseModel)):
        __tablename__ = "mcp_idempotency_counters"
        label: str

        @POST("bump", idempotency={"scope": "application"})
        def bump(self, label: str = "a") -> dict[str, int]:
            Session.add(Counter(label=label))
            Session.flush()
            return {"count": Session.query(Counter).count()}

        @POST("seen", idempotency={"scope": "application"})
        def seen(self) -> dict[str, Any]:
            return {"key": self.request.headers.get("idempotency-key")}

        @GET("plain")
        def plain(self) -> dict[str, Any]:
            return {
                "key": self.request.headers.get("idempotency-key"),
                "count": Session.query(Counter).count(),
            }

    app = Stackemic(
        "mcp-idempotency",
        stacks=[Counter],
        database=testing_database_for([Counter]),
        plugins=[Idempotency()],
        adapters=[FastMCPAdapter()],
        mode="dev",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    app.fastmcp.server(
        "agent",
        endpoints=["Counter.bump", "Counter.seen", "Counter.plain"],
        access="public",
        transports=("in-process", "streamable-http"),
        **server_options,
    )
    return app


@asynccontextmanager
async def _connect(app: Stackemic, transport: str, protocol: str, headers=None):
    if transport == "in-process":
        async with app.mcp.client("agent", protocol=protocol) as client:
            yield client
        return

    def http_client(**options: Any) -> httpx.AsyncClient:
        options["transport"] = httpx.ASGITransport(app=app.app)
        return httpx.AsyncClient(**options)

    url = app.mcp.url("agent", base_url="http://127.0.0.1")
    http = StreamableHttpTransport(url, headers=headers, httpx_client_factory=http_client)
    async with Client(http, mode=MODES[protocol]) as client:
        yield client


async def _call(client: Any, tool: str, **arguments: Any) -> Any:
    return await client.call_tool(tool, arguments, raise_on_error=False)


def _code(result: Any) -> str:
    assert result.is_error, result
    return result.structured_content["detail"]["code"]


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["modern", "legacy"])
@pytest.mark.parametrize("transport", ["in-process", "streamable-http"])
async def test_one_key_applies_one_change(transport: str, protocol: str) -> None:
    app = _app()
    async with app.app.router.lifespan_context(app.app):
        async with _connect(app, transport, protocol) as client:
            first = await _call(client, "counter_bump", idempotency_key="k1", label="a")
            replay = await _call(client, "counter_bump", idempotency_key="k1", label="a")
            conflict = await _call(client, "counter_bump", idempotency_key="k1", label="b")
            other = await _call(client, "counter_bump", idempotency_key="k2", label="a")

    assert not first.is_error, first
    assert first.structured_content == replay.structured_content == {"count": 1}
    assert not (first.meta or {}).get("stackemic")
    assert replay.meta["stackemic"] == {"idempotency_replayed": True}
    assert _code(conflict) == "idempotency_key_conflict"
    assert other.structured_content == {"count": 2}


class _LosesOneAnswer(httpx.ASGITransport):
    """Let the server finish one tool call, then drop the connection before its answer."""

    lost = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        answered = response.status_code == 200 and b'"tools/call"' in await request.aread()
        if answered and not self.lost:
            type(self).lost += 1
            raise httpx.ReadError("connection lost", request=request)
        return response


@pytest.mark.asyncio
async def test_a_retry_after_a_lost_answer_applies_one_change(monkeypatch) -> None:
    app = _app()
    arguments = {"idempotency_key": "retry-me"}
    async with app.app.router.lifespan_context(app.app):
        with monkeypatch.context() as patched:
            patched.setattr(httpx, "ASGITransport", _LosesOneAnswer)
            with pytest.raises(Exception):  # noqa: B017 - the client library picks the type
                async with _connect(app, "streamable-http", "modern") as client:
                    await client.call_tool("counter_bump", arguments, timeout=5)
        assert _LosesOneAnswer.lost == 1
        async with _connect(app, "streamable-http", "modern") as client:
            before = await _call(client, "counter_plain")
            retry = await _call(client, "counter_bump", **arguments)
    assert before.structured_content["count"] == 1
    assert retry.structured_content == {"count": 1}
    assert retry.meta["stackemic"] == {"idempotency_replayed": True}


@pytest.mark.asyncio
async def test_sessions_with_equal_request_ids_do_not_share_a_change() -> None:
    app = _app()
    async with app.app.router.lifespan_context(app.app):
        counts = []
        for key in ("first-session", "second-session"):
            async with _connect(app, "in-process", "legacy") as client:
                result = await _call(client, "counter_bump", idempotency_key=key)
                counts.append(result.structured_content["count"])
    assert counts == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{}, {"idempotency_key": " "}, {"idempotency_key": None}])
async def test_a_call_without_a_key_is_refused_and_names_the_argument(arguments: dict) -> None:
    app = _app()
    async with app.app.router.lifespan_context(app.app):
        async with _connect(app, "in-process", "modern") as client:
            refused = await _call(client, "counter_bump", **arguments)
            plain = await _call(client, "counter_plain")
    assert _code(refused) == "idempotency_key_required"
    assert "idempotency_key" in refused.structured_content["detail"]["message"]
    assert plain.structured_content["count"] == 0


@pytest.mark.asyncio
async def test_invalid_keys_are_tool_errors() -> None:
    app = _app()
    async with app.app.router.lifespan_context(app.app):
        async with _connect(app, "in-process", "modern") as client:
            too_long = await _call(client, "counter_bump", idempotency_key="k" * 256)
            longest = await _call(client, "counter_bump", idempotency_key="k" * 255)
            number = await _call(client, "counter_bump", idempotency_key=7)
    assert _code(too_long) == "idempotency_key_too_long"
    assert not longest.is_error
    assert _code(number) == "invalid_mcp_arguments"


@pytest.mark.asyncio
async def test_a_connection_header_never_supplies_the_key() -> None:
    app = _app()
    fixed = {"Idempotency-Key": "fixed"}
    async with app.app.router.lifespan_context(app.app):
        async with _connect(app, "streamable-http", "modern", headers=fixed) as client:
            refused = await _call(client, "counter_bump")
            seen = await _call(client, "counter_seen", idempotency_key="call-key")
            plain = await _call(client, "counter_plain")
    assert _code(refused) == "idempotency_key_required"
    assert seen.structured_content == {"key": "call-key"}
    assert plain.structured_content == {"key": None, "count": 0}


@pytest.mark.asyncio
async def test_only_idempotent_tools_publish_the_key() -> None:
    app = _app()
    async with app.app.router.lifespan_context(app.app):
        async with _connect(app, "in-process", "modern") as client:
            tools = {tool.name: tool.input_schema for tool in await client.list_tools()}
    schema = tools["counter_bump"]
    assert "idempotency_key" in schema["required"]
    published = schema["properties"]["idempotency_key"]
    assert published["type"] == "string"
    assert published["maxLength"] == 255
    assert "same key" in published["description"]
    assert "idempotency_key" not in tools["counter_plain"].get("properties", {})


def _colliding(endpoints: Any) -> None:
    class Import(Stack(BaseModel)):
        __tablename__ = "mcp_idempotency_collision"

        @POST("run", idempotency={"scope": "application"})
        def run(self, idempotency_key: str) -> dict[str, str]:
            return {"value": idempotency_key}

    app = Stackemic(
        "mcp-idempotency-collision",
        stacks=[Import],
        database=testing_database_for([Import]),
        plugins=[Idempotency()],
        adapters=[FastMCPAdapter()],
    )
    app.fastmcp.server("agent", endpoints=endpoints, access="public")


def test_an_endpoint_argument_with_the_same_name_must_be_renamed() -> None:
    with pytest.raises(ValueError, match="'idempotency_key' is reserved"):
        _colliding(["Import.run"])
    _colliding({"Import.run": {"arguments": {"idempotency_key": {"name": "import_key"}}}})
