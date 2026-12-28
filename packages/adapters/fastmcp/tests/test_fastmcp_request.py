from __future__ import annotations

from types import SimpleNamespace

import pytest
from mcp.types import Root
from stackemic.adapters.fastmcp.request import (
    MCPRequestContext,
    build_mcp_transport_request,
    mcp_request_state,
    pop_fastmcp_request_context,
    resolve_active_fastmcp_request,
)
from stackemic.adapters.fastmcp.runtime.state import MCPSessionState


@pytest.mark.asyncio
async def test_explicit_request_context_is_normalized_without_application_state() -> None:
    async def list_roots():
        return [Root(uri="file:///workspace", name="workspace")]

    explicit = SimpleNamespace(
        headers={"Authorization": "Bearer explicit", "X-Request-ID": "header-id"},
        client=SimpleNamespace(host="127.0.0.1", port=4312),
        client_id="client-a",
        state=SimpleNamespace(_state={"request_id": "state-id", "tenant": "alpha"}),
        url="https://example.test/mcp",
        transport="streamable-http",
        session=object(),
        session_id="session-a",
        list_roots=list_roots,
    )

    resolved = await resolve_active_fastmcp_request(explicit)

    assert resolved is not None
    assert resolved.headers == {
        "authorization": "Bearer explicit",
        "x-request-id": "header-id",
    }
    assert resolved.client is explicit.client
    assert resolved.client_id == "client-a"
    assert resolved.url == "https://example.test/mcp"
    assert resolved.transport == "streamable-http"
    assert resolved.session is explicit.session
    assert resolved.session_id == "session-a"
    assert resolved.request_id == "state-id"
    assert resolved.roots == ({"uri": "file:///workspace", "name": "workspace"},)
    assert mcp_request_state(resolved) == {"request_id": "state-id", "tenant": "alpha"}
    assert resolved.session_state.enabled is False


@pytest.mark.asyncio
async def test_explicit_fastmcp_context_exposes_native_session_state() -> None:
    values: dict[str, object] = {}

    async def get_state(key: str) -> object | None:
        return values.get(key)

    async def set_state(key: str, value: object) -> None:
        values[key] = value

    async def delete_state(key: str) -> None:
        values.pop(key, None)

    explicit = SimpleNamespace(
        headers={},
        session_id="session-a",
        get_state=get_state,
        set_state=set_state,
        delete_state=delete_state,
    )

    resolved = await resolve_active_fastmcp_request(explicit)

    assert resolved is not None
    assert isinstance(resolved.session_state, MCPSessionState)
    assert resolved.session_state.enabled is True
    assert resolved.session_state.session_id == "session-a"
    await resolved.session_state.set("cursor", {"offset": 12})
    assert await resolved.session_state.get("cursor") == {"offset": 12}
    await resolved.session_state.delete("cursor")
    assert await resolved.session_state.get("cursor") is None


@pytest.mark.asyncio
async def test_disabled_session_state_fails_explicitly() -> None:
    state = MCPSessionState.disabled()

    assert state.enabled is False
    with pytest.raises(RuntimeError, match="MCP session state is unavailable"):
        await state.get("cursor")


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["", "   "])
async def test_session_state_rejects_empty_keys(key: str) -> None:
    async def unused(*args: object) -> None:
        del args

    state = MCPSessionState(
        session_id="session-a",
        get_state=unused,
        set_state=unused,
        delete_state=unused,
    )

    with pytest.raises(ValueError, match="must not be empty"):
        await state.get(key)


@pytest.mark.asyncio
async def test_normalized_explicit_context_is_authoritative() -> None:
    explicit = MCPRequestContext(
        headers={"authorization": "Bearer stable"},
        request_id="request-a",
    )

    assert await resolve_active_fastmcp_request(explicit) is explicit


@pytest.mark.asyncio
async def test_explicit_mapping_context_is_supported_for_in_process_calls() -> None:
    resolved = await resolve_active_fastmcp_request(
        {
            "headers": {"Authorization": "Bearer mapping"},
            "state": {"request_id": "mapping-request"},
            "roots": [{"uri": "file:///mapping"}],
        }
    )

    assert resolved is not None
    assert resolved.headers == {"authorization": "Bearer mapping"}
    assert resolved.request_id == "mapping-request"
    assert resolved.roots == ({"uri": "file:///mapping"},)


def test_reserved_request_context_is_not_consumed_when_it_is_a_route_parameter() -> None:
    supplied = SimpleNamespace(headers={"authorization": "Bearer route-value"})
    kwargs = {"request_context": supplied}

    assert pop_fastmcp_request_context(kwargs, route_param_names=("request_context",)) is None
    assert kwargs == {"request_context": supplied}


def test_reserved_explicit_request_context_is_removed_from_endpoint_arguments() -> None:
    supplied = SimpleNamespace(headers={"authorization": "Bearer explicit"})
    kwargs = {"id": "123", "_request_context": supplied}

    assert pop_fastmcp_request_context(kwargs) is supplied
    assert kwargs == {"id": "123"}


@pytest.mark.parametrize("supplied", [{"headers": {"authorization": "Bearer forged"}}, None, 3])
def test_reserved_key_with_client_data_is_left_for_binding_to_reject(supplied) -> None:
    kwargs = {"id": "123", "_request_context": supplied}

    assert pop_fastmcp_request_context(kwargs) is None
    assert kwargs == {"id": "123", "_request_context": supplied}


def test_transport_request_preserves_request_local_user_state() -> None:
    user = object()

    request = build_mcp_transport_request(
        headers={},
        state={"user": user, "tenant": "alpha"},
    )

    assert request.state.user is user
    assert request.state.tenant == "alpha"
