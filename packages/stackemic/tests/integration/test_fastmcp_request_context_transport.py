from __future__ import annotations

import asyncio
import socket
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import httpx2
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import SSETransport, StreamableHttpTransport
from mcp.types import Root
from stackemic import GET, POST, STREAM, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.errors import PermissionDeniedError, StackemicError
from stackemic.tooling.testing.helpers import testing_database_for

from ._entrypoints import bind_mcp

TOKEN = "transport-secret"
CONCURRENT_TOKENS = {"request-a-token", "request-b-token"}


def _tool_data(result):
    assert result.structured_content is not None
    assert result.data is not None
    assert len(result.content) == 1
    return result.structured_content


class ContextSurface(Stack(BaseModel)):
    @POST("inspect")
    def inspect(self) -> dict[str, object]:
        state = self.request.state
        client = self.request.client
        return {
            "authorization": self.request.headers.get("authorization"),
            "correlation": self.request.headers.get("x-correlation-id"),
            "request_id": getattr(state, "request_id", None),
            "url": str(self.request.url),
            "transport": self.plugins.mcp.transport,
            "client": {
                "host": getattr(client, "host", None),
                "port": getattr(client, "port", None),
            },
            "client_id": self.plugins.mcp.client_id,
            "client_name": self.plugins.mcp.client_name,
            "session_request_id": self.plugins.mcp.session.request_id,
            "roots": list(self.plugins.mcp.roots),
            "workspace_path": self.plugins.mcp.session.workspace_path,
        }

    @POST("session-state")
    async def session_state(
        self,
        operation: str,
        key: str,
        value: str | None = None,
    ) -> dict[str, object]:
        state = self.plugins.mcp.session.state
        if operation == "set":
            await state.set(key, value)
        elif operation == "delete":
            await state.delete(key)
        elif operation != "get":
            raise ValueError(f"Unknown operation: {operation}")
        return {
            "session_id": state.session_id,
            "scope": self.plugins.mcp.session.scope,
            "value": await state.get(key),
        }


def _auth_policy(spec, request, config) -> None:
    authorization = request.headers.get("authorization")
    accepted = {f"Bearer {TOKEN}", *(f"Bearer {token}" for token in CONCURRENT_TOKENS)}
    if authorization not in accepted:
        raise PermissionDeniedError("Authentication required")


def _runtime(*, transports=("streamable-http", "sse"), workspace_roots=None) -> Stackemic:
    bound_app = Stackemic(
        "fastmcp-request-context",
        stacks=[ContextSurface],
        database=testing_database_for([ContextSurface]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        auth_policy=_auth_policy,
    )
    bind_mcp(
        bound_app,
        include=("ContextSurface.*",),
        access=True,
        transports=transports,
        workspace_roots=workspace_roots,
    )
    return bound_app


def _public_runtime(*, transports=("streamable-http", "sse")) -> Stackemic:
    bound_app = Stackemic(
        "fastmcp-request-context-public",
        stacks=[ContextSurface],
        database=testing_database_for([ContextSurface]),
        adapters=[FastMCPAdapter()],
        plugins=[],
    )
    bind_mcp(
        bound_app,
        include=("ContextSurface.*",),
        access=False,
        transports=transports,
    )
    return bound_app


async def _set_then_get(writer: Client, reader: Client, key: str = "cursor") -> tuple:
    written = _tool_data(
        await writer.call_tool(
            "contextsurface_session_state",
            {"operation": "set", "key": key, "value": "page-2"},
        )
    )
    again = _tool_data(
        await writer.call_tool("contextsurface_session_state", {"operation": "get", "key": key})
    )
    other = _tool_data(
        await reader.call_tool("contextsurface_session_state", {"operation": "get", "key": key})
    )
    return written, again, other


def _httpx_client_factory(app):
    def factory(**kwargs):
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app.app),
            base_url="http://testserver",
            **kwargs,
        )

    return factory


@contextmanager
def _serve(app):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            lifespan="on",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2)
        raise RuntimeError("FastMCP ASGI test server failed to start")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@asynccontextmanager
async def _client(
    app,
    *,
    transport: str,
    token: str | None,
    correlation: str,
):
    headers = {"x-correlation-id": correlation}
    auth = token
    url = app.mcp.url("default", transport=transport, base_url="http://testserver")
    if transport == "sse":
        url = f"{url.rstrip('/')}/"
    transport_cls = StreamableHttpTransport if transport == "streamable-http" else SSETransport
    client = Client(
        transport_cls(
            url,
            headers=headers,
            auth=auth,
            httpx_client_factory=_httpx_client_factory(app),
        )
    )
    async with client:
        yield client


@pytest.mark.integration
@pytest.mark.asyncio
async def test_standard_adapter_authenticates_real_streamable_http_request() -> None:
    app = _runtime()

    with _serve(app.app) as base_url:
        url = app.mcp.url(
            "default",
            transport="streamable-http",
            base_url=base_url,
        )
        client = Client(
            StreamableHttpTransport(
                url,
                headers={"x-correlation-id": "request-a"},
                auth=TOKEN,
            ),
            roots=[Root(uri="file:///workspace")],
        )
        async with client:
            result = await client.call_tool("contextsurface_inspect", {})

    payload = _tool_data(result)
    assert payload["authorization"] == f"Bearer {TOKEN}"
    assert payload["correlation"] == "request-a"
    assert payload["request_id"]
    assert payload["url"].rstrip("/").endswith("/mcp/default")
    assert payload["transport"] == "streamable-http"
    assert payload["client"]["host"] == "127.0.0.1"
    assert payload["roots"] == [{"uri": "file:///workspace"}]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_streamable_http_transport_uses_fallback_but_roots_override_it(
    tmp_path: Path,
) -> None:
    app = _runtime(workspace_roots=(str(tmp_path),))
    fallback = tmp_path / "fallback"
    root = tmp_path / "root"
    fallback.mkdir()
    root.mkdir()

    with _serve(app.app) as base_url:
        url = app.mcp.url(
            "default",
            transport="streamable-http",
            base_url=base_url,
        )
        fallback_client = Client(
            StreamableHttpTransport(
                url,
                headers={
                    "x-stackemic-default-workspace-path": str(fallback),
                },
                auth=TOKEN,
            )
        )
        async with fallback_client:
            fallback_result = await fallback_client.call_tool(
                "contextsurface_inspect",
                {},
            )

        rooted_client = Client(
            StreamableHttpTransport(
                url,
                headers={
                    "x-stackemic-default-workspace-path": str(fallback),
                },
                auth=TOKEN,
            ),
            roots=[Root(uri=root.as_uri())],
        )
        async with rooted_client:
            rooted_result = await rooted_client.call_tool(
                "contextsurface_inspect",
                {},
            )

    assert _tool_data(fallback_result)["workspace_path"] == str(fallback.resolve())
    assert _tool_data(rooted_result)["workspace_path"] == str(root.resolve())


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "wrong-token"])
async def test_standard_adapter_rejects_missing_or_wrong_streamable_http_bearer(token) -> None:
    app = _runtime()
    headers = {"accept": "application/json, text/event-stream"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"

    headers = {"accept": "application/json, text/event-stream"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    url = app.mcp.url("default", transport="streamable-http", base_url="http://testserver")

    async with app.app.router.lifespan_context(app.app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app.app)) as http:
            for method in ("initialize", "tools/list", "tools/call"):
                response = await http.post(
                    url, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method}
                )
                assert response.status_code == 401
                assert response.headers["www-authenticate"].startswith("Bearer")
                assert "requestcontextsurface" not in response.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_streamable_http_requests_keep_context_isolated() -> None:
    app = _runtime()

    async with app.app.router.lifespan_context(app.app):
        async with (
            _client(
                app,
                transport="streamable-http",
                token="request-a-token",
                correlation="request-a",
            ) as client_a,
            _client(
                app,
                transport="streamable-http",
                token="request-b-token",
                correlation="request-b",
            ) as client_b,
        ):
            result_a, result_b = await asyncio.gather(
                client_a.call_tool("contextsurface_inspect", {}),
                client_b.call_tool("contextsurface_inspect", {}),
            )

    payload_a = _tool_data(result_a)
    payload_b = _tool_data(result_b)
    assert payload_a["correlation"] == "request-a"
    assert payload_b["correlation"] == "request-b"
    assert payload_a["request_id"] != payload_b["request_id"]
    assert payload_a["authorization"] == "Bearer request-a-token"
    assert payload_b["authorization"] == "Bearer request-b-token"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
async def test_session_state_persists_per_client_and_is_isolated(transport: str) -> None:
    app = _runtime(transports=(transport,))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport=transport, base_url=base_url)
        if transport == "sse":
            url = f"{url.rstrip('/')}/"
        transport_cls = StreamableHttpTransport if transport == "streamable-http" else SSETransport
        client_a = Client(
            transport_cls(
                url,
                headers={"x-correlation-id": "request-a"},
                auth="request-a-token",
            )
        )
        client_b = Client(
            transport_cls(
                url,
                headers={"x-correlation-id": "request-b"},
                auth="request-b-token",
            )
        )
        async with client_a, client_b:
            set_result = await client_a.call_tool(
                "contextsurface_session_state",
                {"operation": "set", "key": "cursor", "value": "page-2"},
            )
            same_session = await client_a.call_tool(
                "contextsurface_session_state",
                {"operation": "get", "key": "cursor"},
            )
            other_session = await client_b.call_tool(
                "contextsurface_session_state",
                {"operation": "get", "key": "cursor"},
            )

    set_payload = _tool_data(set_result)
    same_payload = _tool_data(same_session)
    other_payload = _tool_data(other_session)
    assert set_payload["value"] == "page-2"
    assert same_payload["value"] == "page-2"
    assert same_payload["session_id"] == set_payload["session_id"]
    assert other_payload["value"] is None
    assert other_payload["session_id"] != set_payload["session_id"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_standard_adapter_authenticates_real_sse_request() -> None:
    app = _runtime(transports=("sse",))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport="sse", base_url=base_url)
        client = Client(
            SSETransport(
                f"{url.rstrip('/')}/",
                headers={"x-correlation-id": "sse-a"},
                auth=TOKEN,
            )
        )
        async with client:
            result = await client.call_tool("contextsurface_inspect", {})

    payload = _tool_data(result)
    assert payload["authorization"] == f"Bearer {TOKEN}"
    assert payload["correlation"] == "sse-a"
    assert payload["transport"] == "sse"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_modern_http_session_state_is_scoped_to_the_credential() -> None:
    app = _runtime(transports=("streamable-http",))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport="streamable-http", base_url=base_url)
        client_a = Client(StreamableHttpTransport(url, auth="request-a-token"))
        client_b = Client(StreamableHttpTransport(url, auth="request-b-token"))
        async with client_a, client_b:
            written, again, other = await _set_then_get(client_a, client_b)

    assert written["scope"] == again["scope"] == other["scope"] == "credential"
    assert again["value"] == "page-2"
    assert other["value"] is None
    assert "request-a-token" not in str(written["session_id"])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_clients_that_share_a_credential_are_separated_by_their_session_header() -> None:
    app = _runtime(transports=("streamable-http",))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport="streamable-http", base_url=base_url)
        alice = Client(
            StreamableHttpTransport(url, auth=TOKEN, headers={"mcp-session-id": "alice"})
        )
        bob = Client(StreamableHttpTransport(url, auth=TOKEN, headers={"mcp-session-id": "bob"}))
        async with alice, bob:
            written, again, other = await _set_then_get(alice, bob)

    assert written["scope"] == other["scope"] == "credential"
    assert again["value"] == "page-2"
    assert other["value"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_legacy_http_session_state_is_scoped_to_the_mcp_session() -> None:
    app = _runtime(transports=("streamable-http",))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport="streamable-http", base_url=base_url)
        client_a = Client(StreamableHttpTransport(url, auth=TOKEN), mode="legacy")
        client_b = Client(StreamableHttpTransport(url, auth=TOKEN), mode="legacy")
        async with client_a, client_b:
            written, again, other = await _set_then_get(client_a, client_b)

    assert written["scope"] == "session"
    assert again["value"] == "page-2"
    assert other["value"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_modern_http_without_credential_uses_the_session_header() -> None:
    app = _public_runtime(transports=("streamable-http",))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport="streamable-http", base_url=base_url)
        first = Client(StreamableHttpTransport(url, headers={"mcp-session-id": "one"}))
        second = Client(StreamableHttpTransport(url, headers={"mcp-session-id": "two"}))
        async with first, second:
            written, again, other = await _set_then_get(first, second)

    assert written["scope"] == "header"
    assert again["value"] == "page-2"
    assert other["value"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_modern_http_without_credential_or_header_explains_missing_state(caplog) -> None:
    app = _public_runtime(transports=("streamable-http",))

    with _serve(app.app) as base_url:
        url = app.mcp.url("default", transport="streamable-http", base_url=base_url)
        async with Client(StreamableHttpTransport(url)) as client:
            first = await client.call_tool(
                "contextsurface_session_state",
                {"operation": "get", "key": "cursor"},
                raise_on_error=False,
            )
            second = await client.call_tool(
                "contextsurface_session_state",
                {"operation": "get", "key": "cursor"},
                raise_on_error=False,
            )

    assert first.is_error and second.is_error
    message = " ".join(getattr(item, "text", "") for item in first.content)
    assert "no credential and no mcp-session-id header" in message
    assert "Configure auth for this MCP server" in message
    warnings = [
        record
        for record in caplog.records
        if record.name == "stackemic.adapters.fastmcp.runtime.state"
        and record.levelname == "WARNING"
        and "no credential and no mcp-session-id header" in record.getMessage()
    ]
    assert len(warnings) == 1


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(("protocol", "scope"), [("modern", "process"), ("legacy", "session")])
async def test_in_memory_client_protocol_option_selects_the_session_scope(
    protocol: str, scope: str
) -> None:
    app = _public_runtime()

    async with app.app.router.lifespan_context(app.app):
        async with app.mcp.client("default", protocol=protocol) as client:
            written = _tool_data(
                await client.call_tool(
                    "contextsurface_session_state",
                    {"operation": "set", "key": "cursor", "value": "page-2"},
                )
            )
            again = _tool_data(
                await client.call_tool(
                    "contextsurface_session_state",
                    {"operation": "get", "key": "cursor"},
                )
            )
            inspected = _tool_data(await client.call_tool("contextsurface_inspect", {}))

    assert written["scope"] == again["scope"] == scope
    assert again["value"] == "page-2"
    assert inspected["client_name"] == "default"
    assert inspected["session_request_id"]


class OutputGone(StackemicError):
    status = 410
    code = "output_gone"
    safe_to_expose = True


class StreamSurface(Stack(BaseModel)):
    @STREAM
    @GET("counted")
    async def counted(self):
        yield {"n": 0}
        yield {"n": 1}

    @STREAM
    @GET("vanishing")
    async def vanishing(self):
        yield {"n": 0}
        raise OutputGone("output is gone")


def _stream_runtime() -> Stackemic:
    bound_app = Stackemic(
        "fastmcp-stream-values",
        stacks=[StreamSurface],
        database=testing_database_for([StreamSurface]),
        adapters=[FastMCPAdapter()],
        plugins=[],
    )
    bind_mcp(bound_app, include=("StreamSurface.*",), access=False)
    return bound_app


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_tool_returns_handler_values() -> None:
    app = _stream_runtime()

    async with app.app.router.lifespan_context(app.app):
        async with app.mcp.client("default") as client:
            result = await client.call_tool("streamsurface_counted", {})

    assert result.structured_content == {"result": [{"n": 0}, {"n": 1}]}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_tool_error_is_a_tool_failure() -> None:
    app = _stream_runtime()

    async with app.app.router.lifespan_context(app.app):
        async with app.mcp.client("default") as client:
            result = await client.call_tool("streamsurface_vanishing", {}, raise_on_error=False)

    assert result.is_error is True
    assert result.structured_content["detail"]["code"] == "output_gone"
