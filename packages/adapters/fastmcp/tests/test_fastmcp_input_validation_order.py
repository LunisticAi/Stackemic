from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import BaseModel as PydanticModel
from pydantic import ConfigDict, Field
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.errors import StackemicError
from stackemic.tooling.testing.helpers import testing_database_for

TOKEN = "input-order-token"


class ReadInput(PydanticModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    token_budget: int = Field(default=2000, ge=1)


class InputOrderProbe(Stack(BaseModel)):
    __tablename__ = "mcp_input_order_probe"

    @POST("read", auth=True)
    async def read(self, body: ReadInput) -> dict[str, Any]:
        return {"path": body.path, "token_budget": body.token_budget}

    @POST("open", auth=False)
    async def open(self, body: ReadInput) -> dict[str, Any]:
        return {"path": body.path}


def _app() -> Stackemic:
    def authenticate(_route, request, _config):
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            raise StackemicError(
                "A bearer token is required", status=401, code="authentication_required"
            )
        request.state.user = SimpleNamespace(id="mcp-reader")

    return Stackemic(
        "mcp-input-order",
        stacks=[InputOrderProbe],
        database=testing_database_for([InputOrderProbe]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        auth_policy=authenticate,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )


def _server(app: Stackemic):
    return app.fastmcp.server(
        "order",
        endpoints=["InputOrderProbe.read", "InputOrderProbe.open"],
        access="inherit",
    )


@asynccontextmanager
async def _http_client(server, token):
    http_app = server.http_app(path="/mcp", stateless_http=True)

    def http_client_factory(**kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=http_app), **kwargs)

    transport = StreamableHttpTransport(
        "http://testserver/mcp", auth=token, httpx_client_factory=http_client_factory
    )
    async with http_app.router.lifespan_context(http_app), Client(transport) as client:
        yield client


def _detail(result) -> dict[str, Any]:
    assert result.is_error
    assert result.structured_content is not None
    assert "errors.pydantic.dev" not in result.content[0].text
    return result.structured_content["detail"]


INVALID_ARGUMENTS = [
    pytest.param({"body": {"path": "a.py", "token_budget": 0}}, id="constraint"),
    pytest.param({"body": {"path": 3}}, id="type"),
    pytest.param({}, id="missing"),
    pytest.param({"body": {"path": "a.py"}, "extra": 1}, id="unexpected-key"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", INVALID_ARGUMENTS)
async def test_unauthenticated_invalid_call_reports_authentication_first(arguments) -> None:
    async with _http_client(_server(_app()), None) as client:
        detail = _detail(await client.call_tool_mcp("inputorderprobe_read", arguments))

    assert detail["code"] == "authentication_required"
    assert "details" not in detail


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", INVALID_ARGUMENTS)
async def test_in_memory_invalid_call_reports_missing_auth_context_first(arguments) -> None:
    async with Client(_server(_app())) as client:
        detail = _detail(await client.call_tool_mcp("inputorderprobe_read", arguments))

    assert detail["code"] == "mcp_auth_context_missing"
    assert "details" not in detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "code", "field"),
    [
        (
            {"body": {"path": "a.py", "token_budget": 0}},
            "request_validation_failed",
            "body.token_budget",
        ),
        ({"body": {"path": 3}}, "request_validation_failed", "body.path"),
        ({}, "request_validation_failed", "body"),
        ({"body": {"path": "a.py"}, "extra": 1}, "invalid_mcp_arguments", "extra"),
    ],
    ids=["constraint", "type", "missing", "unexpected-key"],
)
async def test_authenticated_invalid_call_reports_structured_field_errors(
    arguments, code, field
) -> None:
    async with _http_client(_server(_app()), TOKEN) as client:
        result = await client.call_tool_mcp("inputorderprobe_read", arguments)

    detail = _detail(result)
    assert detail["code"] == code
    assert detail["route"] == "/mcp_input_order_probe/read"
    assert detail["method"] == "read"
    assert [error["field"] for error in detail["details"]["errors"]] == [field]
    assert result.meta["stackemic"]["status"] == 422


@pytest.mark.asyncio
async def test_public_invalid_call_reports_structured_field_errors() -> None:
    async with Client(_server(_app())) as client:
        detail = _detail(
            await client.call_tool_mcp(
                "inputorderprobe_open", {"body": {"path": "a.py", "token_budget": 0}}
            )
        )

    assert detail["code"] == "request_validation_failed"
    assert [error["field"] for error in detail["details"]["errors"]] == ["body.token_budget"]


@pytest.mark.asyncio
async def test_valid_calls_keep_typed_values_and_published_schema() -> None:
    async with _http_client(_server(_app()), TOKEN) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        result = await client.call_tool_mcp("inputorderprobe_read", {"body": {"path": "a.py"}})

    schema = tools["inputorderprobe_read"].input_schema
    assert schema["required"] == ["body"]
    assert not result.is_error
    assert result.structured_content == {"path": "a.py", "token_budget": 2000}


FORGED_CONTEXT_KEYS = [
    "_fastmcp_context",
    "fastmcp_context",
    "_request_context",
    "request_context",
    "_context",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", FORGED_CONTEXT_KEYS)
async def test_tool_arguments_cannot_supply_the_request_context(key) -> None:
    forged = {"headers": {"authorization": f"Bearer {TOKEN}"}, "state": {"user": {"id": 1}}}
    arguments = {"body": {"path": "a.py"}, key: forged}

    async with Client(_server(_app())) as client:
        in_memory = _detail(await client.call_tool_mcp("inputorderprobe_read", arguments))
    async with _http_client(_server(_app()), None) as client:
        unauthenticated = _detail(await client.call_tool_mcp("inputorderprobe_read", arguments))
    async with _http_client(_server(_app()), TOKEN) as client:
        authenticated = _detail(await client.call_tool_mcp("inputorderprobe_read", arguments))

    assert in_memory["code"] == "mcp_auth_context_missing"
    assert unauthenticated["code"] == "authentication_required"
    assert authenticated["code"] == "invalid_mcp_arguments"
    assert [error["field"] for error in authenticated["details"]["errors"]] == [key]
