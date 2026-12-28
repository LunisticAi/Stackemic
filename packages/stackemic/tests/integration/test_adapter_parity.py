from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.sdk import RuntimeToolsConfig
from stackemic.adapters.sdk.testing import build_conformance_app, conformance_route_spec
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.execution.contracts import ExecutionResult


def _test_client(target: Any) -> Any:
    try:
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
    except ImportError:
        pytest.skip("starlette test client is required for adapter parity tests")
    return TestClient(target)


def _runtime_instance(route: Any) -> SimpleNamespace:
    return SimpleNamespace(
        name="demo",
        config=True,
        routes=(route,),
        readiness_timeout_seconds=0.01,
        session_factory=None,
        _plugin_manager=SimpleNamespace(evaluate_readiness=None),
    )


def _apps(
    *, route: Any | None = None, results: dict[str, ExecutionResult] | None = None
) -> tuple[Any, Any]:
    runtime_tools = RuntimeToolsConfig(health=True, devtools=True, loopback=True)
    routes = (route,) if route is not None else None
    fastapi_app, _fastapi_executor, fastapi_routes = build_conformance_app(
        FastAPIAdapter(),
        routes=routes,
        results=results,
        runtime_tools=runtime_tools,
    )
    starlette_app, _starlette_executor, starlette_routes = build_conformance_app(
        StarletteAdapter(),
        routes=routes,
        results=results,
        runtime_tools=runtime_tools,
    )
    fastapi_app.state.stackemic_instance = _runtime_instance(fastapi_routes[0])
    starlette_app.state.stackemic_instance = _runtime_instance(starlette_routes[0])
    return fastapi_app, starlette_app


def test_adapters_return_matching_basic_route_responses() -> None:
    fastapi_app, starlette_app = _apps()
    fastapi = _test_client(fastapi_app)
    starlette = _test_client(starlette_app)

    for method, path, kwargs in (
        ("get", "/items/123?filter=active", {}),
        ("post", "/items", {"json": {"name": "widget", "count": 3}}),
    ):
        fastapi_response = getattr(fastapi, method)(path, **kwargs)
        starlette_response = getattr(starlette, method)(path, **kwargs)

        assert fastapi_response.status_code == starlette_response.status_code
        assert fastapi_response.json() == starlette_response.json()


def test_adapters_return_matching_body_limit_errors() -> None:
    route = conformance_route_spec(
        method="POST",
        path="/items",
        method_name="create_item",
        max_body_bytes=8,
    )
    results = {"create_item": ExecutionResult(status=201, data={"created": True})}
    fastapi_app, starlette_app = _apps(route=route, results=results)

    fastapi_response = _test_client(fastapi_app).post("/items", json={"name": "toolong"})
    starlette_response = _test_client(starlette_app).post("/items", json={"name": "toolong"})

    assert fastapi_response.status_code == starlette_response.status_code == 413
    assert fastapi_response.json() == starlette_response.json()


def test_adapters_reject_body_owned_post_fields_from_query() -> None:
    route = conformance_route_spec(
        method="POST",
        path="/items",
        method_name="create_item",
    )
    route.type_info.parameters = {"name": str}
    results = {"create_item": ExecutionResult(status=201, data={"created": True})}
    fastapi_app, starlette_app = _apps(route=route, results=results)

    fastapi_response = _test_client(fastapi_app).post("/items?name=smuggled", json={})
    starlette_response = _test_client(starlette_app).post("/items?name=smuggled", json={})

    assert fastapi_response.status_code == starlette_response.status_code == 422
    assert fastapi_response.json() == starlette_response.json()
    detail = fastapi_response.json()["detail"]
    assert detail["code"] == "request_transport_mismatch"
    assert detail["details"] == {
        "errors": [
            {
                "code": "wrong_location",
                "message": "Expected field in body, not query",
                "field": "name",
            }
        ]
    }


def test_adapters_return_matching_internal_health_response() -> None:
    fastapi_app, starlette_app = _apps()

    fastapi_response = _test_client(fastapi_app).get("/_stackemic/health")
    starlette_response = _test_client(starlette_app).get("/_stackemic/health")

    assert fastapi_response.status_code == starlette_response.status_code == 200
    assert fastapi_response.json() == starlette_response.json()
    assert fastapi_response.headers["cache-control"] == starlette_response.headers["cache-control"]
