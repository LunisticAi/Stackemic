from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import RuntimeToolsConfig
from stackemic.adapters.sdk.testing import conformance_internal_surface_service
from stackemic.adapters.starlette.internal.routes import (
    _surface_endpoint,
    build_internal_routes,
)
from stackemic.runtime.internal.adapter_surfaces import RuntimeInternalSurfaceService


def _payload_from_response(response: object) -> dict:
    body = getattr(response, "body", b"")
    if isinstance(body, memoryview):
        body = body.tobytes()
    if isinstance(body, str):
        body = body.encode("utf-8")
    return json.loads(body.decode("utf-8"))


@pytest.mark.asyncio
async def test_non_loopback_devtools_request_is_forbidden() -> None:
    runtime_instance = SimpleNamespace(
        runtime_tools=RuntimeToolsConfig(devtools=True, health=True, loopback=False)
    )
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(stackemic_instance=runtime_instance),
        ),
        scope={"app": None},
        client=SimpleNamespace(host="198.51.100.10", port=12345),
        scope_client=("198.51.100.10", 12345),
    )
    request.scope["app"] = request.app
    request.scope["client"] = request.scope_client

    endpoint = _surface_endpoint(
        conformance_internal_surface_service(runtime_instance.runtime_tools),
        "/_stackemic/artifacts",
        "artifacts",
    )
    response = await endpoint(request)

    assert response.status_code == 403
    body = response.body
    if isinstance(body, memoryview):
        body = body.tobytes()
    elif isinstance(body, str):
        body = body.encode("utf-8")
    elif not isinstance(body, (bytes, bytearray)):
        body = b""
    payload = json.loads(body.decode("utf-8"))
    assert payload["detail"]["error"] == "runtime_tools_access_denied"


@pytest.mark.asyncio
async def test_health_endpoint_returns_status_identity_and_activation_state() -> None:
    runtime_tools = RuntimeToolsConfig(health=True, devtools=True, loopback=True)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                stackemic_instance=SimpleNamespace(name="app"),
            )
        ),
        client=SimpleNamespace(host="127.0.0.1", port=12345),
    )
    response = await _surface_endpoint(
        conformance_internal_surface_service(runtime_tools),
        "/_stackemic/health",
        "health",
        requires_health=True,
    )(request)
    assert response.status_code == 200
    payload = _payload_from_response(response)
    assert set(payload.keys()) == {"status", "name", "version", "activations", "sync_workers"}
    assert payload["status"] == "ok"
    assert payload["name"] == "app"
    assert isinstance(payload["version"], str)
    assert payload["activations"] == {}


@pytest.mark.asyncio
async def test_ready_endpoint_returns_503_when_devtools_disabled() -> None:
    runtime_instance = SimpleNamespace(
        name="app",
        runtime_tools=RuntimeToolsConfig(devtools=False, health=False, loopback=True),
    )
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(stackemic_instance=runtime_instance),
        ),
        client=SimpleNamespace(host="127.0.0.1", port=12345),
        scope={"app": None, "client": ("127.0.0.1", 12345)},
    )
    request.scope["app"] = request.app
    endpoint = _surface_endpoint(
        conformance_internal_surface_service(runtime_instance.runtime_tools),
        "/_stackemic/ready",
        "readiness",
        requires_health=True,
    )
    response = await endpoint(request)
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_ready_endpoint_does_not_return_routes(tmp_path) -> None:
    runtime_instance = SimpleNamespace(
        name="app",
        project_root=tmp_path,
        runtime_tools=RuntimeToolsConfig(devtools=True, health=True, loopback=True),
        config=SimpleNamespace(),
        routes=[SimpleNamespace(path="/_stackemic/health")],
    )
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                stackemic_instance=runtime_instance,
            ),
            routes=[SimpleNamespace(path="/api/items"), SimpleNamespace(path="/health")],
        ),
        client=SimpleNamespace(host="127.0.0.1", port=12345),
    )
    response = await _surface_endpoint(
        RuntimeInternalSurfaceService(runtime_instance),
        "/_stackemic/ready",
        "readiness",
        requires_health=True,
    )(request)
    assert response.status_code == 503
    payload = _payload_from_response(response)
    assert "routes" not in payload


@pytest.mark.asyncio
async def test_health_guard_denies_non_loopback_without_token() -> None:
    runtime_instance = SimpleNamespace(
        runtime_tools=RuntimeToolsConfig(health=True, devtools=False, loopback=False)
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(stackemic_instance=runtime_instance)),
        client=SimpleNamespace(host="198.51.100.10", port=12345),
        headers={},
    )

    endpoint = _surface_endpoint(
        conformance_internal_surface_service(runtime_instance.runtime_tools),
        "/_stackemic/health",
        "health",
        requires_health=True,
    )
    response = await endpoint(request)

    assert response.status_code == 403
    payload = _payload_from_response(response)
    assert payload["detail"]["error"] == "runtime_tools_access_denied"


@pytest.mark.asyncio
async def test_ready_guard_allows_bearer_token_when_loopback_disabled() -> None:
    runtime_instance = SimpleNamespace(
        runtime_tools=RuntimeToolsConfig(
            health=True, devtools=False, loopback=False, tokens=("internal-token",)
        )
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(stackemic_instance=runtime_instance)),
        client=SimpleNamespace(host="198.51.100.10", port=12345),
        headers={"authorization": "Bearer internal-token"},
    )

    endpoint = _surface_endpoint(
        conformance_internal_surface_service(runtime_instance.runtime_tools),
        "/_stackemic/ready",
        "readiness",
        requires_health=True,
    )
    response = await endpoint(request)

    assert response.status_code == 200
    assert _payload_from_response(response) == {"ok": True, "code": "ok"}


def test_internal_routes_mount_only_requested_runtime_tools() -> None:
    health_paths = {
        route.path
        for route in build_internal_routes(
            internal_surfaces=conformance_internal_surface_service(
                RuntimeToolsConfig(health=True, devtools=False, loopback=True)
            ),
            runtime_tools=RuntimeToolsConfig(health=True, devtools=False, loopback=True),
        )
    }
    devtools_paths = {
        route.path
        for route in build_internal_routes(
            internal_surfaces=conformance_internal_surface_service(
                RuntimeToolsConfig(health=False, devtools=True, loopback=True)
            ),
            runtime_tools=RuntimeToolsConfig(health=False, devtools=True, loopback=True),
        )
    }

    assert health_paths == {"/_stackemic/health", "/_stackemic/ready"}
    assert devtools_paths == {
        "/_stackemic/artifacts",
        "/_stackemic/devtools/view",
        "/_stackemic/runtime",
    }
