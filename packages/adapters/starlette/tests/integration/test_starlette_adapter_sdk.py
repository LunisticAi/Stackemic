from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel as PydanticBaseModel
from stackemic.packaging.distributions import release_line_specifier

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    TestClient = None
    STARLETTE_AVAILABLE = False

from stackemic.adapters.sdk.testing import (
    AdapterConformanceCase,
    build_conformance_app,
    conformance_context,
    conformance_route_spec,
    conformance_route_specs,
)
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.execution.contracts import ExecutionResult

RELEASE_LINE = release_line_specifier()
CONFORMANCE_CASE = AdapterConformanceCase(
    adapter_factory=StarletteAdapter,
    client_factory=TestClient,
    supports_streaming=True,
    output_kind="asgi",
)


class _Startup(PydanticBaseModel):
    managed_venv_root: Path


class _Setup(PydanticBaseModel):
    startup: _Startup


class _Details(PydanticBaseModel):
    revision: dict[str, _Setup]


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_starlette_sdk_router_get_and_post() -> None:
    app, executor, _routes = build_conformance_app(
        CONFORMANCE_CASE.adapter_factory(), backend_name="starlette"
    )
    client = CONFORMANCE_CASE.client_factory(app)

    list_resp = client.get("/items/123?filter=active")
    assert list_resp.status_code == 200
    assert list_resp.json() == {"ok": True}

    post_resp = client.post("/items", json={"name": "alpha"})
    assert post_resp.status_code == 201
    assert post_resp.json() == {"created": True}

    assert executor.requests[0].path_params == {"item_id": "123"}
    assert executor.requests[0].query_params == {"filter": "active"}
    assert executor.requests[0].payload == {"filter": "active", "item_id": "123"}


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_starlette_endpoint_serializes_nested_pydantic_paths() -> None:
    routes = (
        conformance_route_spec(method="GET", path="/setups/detail", method_name="setup_detail"),
    )
    results = {
        "setup_detail": ExecutionResult(
            status=200,
            headers={"x-setup-revision": "revision-1"},
            data=_Details(
                revision={"setup": _Setup(startup=_Startup(managed_venv_root=Path("/tmp/runtime")))}
            ),
        )
    }
    app, _executor, _routes = build_conformance_app(
        CONFORMANCE_CASE.adapter_factory(),
        routes=routes,
        results=results,
        supports_streaming=False,
        backend_name="starlette",
    )

    response = CONFORMANCE_CASE.client_factory(app).get("/setups/detail")

    assert response.status_code == 200
    assert response.headers["x-setup-revision"] == "revision-1"
    assert response.json() == {
        "revision": {
            "setup": {"startup": {"managed_venv_root": "/tmp/runtime"}},
        }
    }


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_starlette_sdk_policy_and_validation_hooks() -> None:
    app, executor, _routes = build_conformance_app(
        CONFORMANCE_CASE.adapter_factory(), backend_name="starlette"
    )
    client = CONFORMANCE_CASE.client_factory(app)

    resp = client.get("/restricted")
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "permission_denied"

    resp = client.post(
        "/items",
        content="{not-json",
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] in {
        "invalid_json",
        "validation_error",
        "validation_failed",
    }

    assert executor.requests[0].route_spec.method_name == "restricted_item"


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_starlette_sdk_streaming_adapter_route() -> None:
    app, _executor, _routes = build_conformance_app(
        CONFORMANCE_CASE.adapter_factory(), backend_name="starlette"
    )
    client = CONFORMANCE_CASE.client_factory(app)

    with client.stream("GET", "/stream") as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        lines = list(resp.iter_lines())
    assert [line for line in lines if line] == ['data: {"n": 1}', 'data: {"n": 2}']


def test_starlette_adapter_builds_documentation_contribution() -> None:
    routes = conformance_route_specs(supports_streaming=False)
    ctx = conformance_context(
        routes,
        executor=object(),
        adapter_name="starlette",
        output_name="starlette",
        backend_name="starlette",
    )

    from stackemic.adapters.sdk import AdapterDocumentationContribution, adapter_documentation_id

    result = StarletteAdapter().build(ctx)
    assert isinstance(result.documentation, AdapterDocumentationContribution)
    assert len(result.projection.routes) == len(routes)
    for exposure, route in zip(result.projection.routes, routes):
        assert exposure.surface_name == "default"
        assert exposure.metadata["documentation_entity_id"] == adapter_documentation_id(
            ctx.output_name, "default", "http.operation", f"{route.http_method} {route.path}"
        )


def test_http_documentation_matches_registered_routes() -> None:
    import tomllib

    from stackemic.adapters.sdk import AdapterDocumentationContext
    from stackemic.adapters.sdk.documentation import validate_adapter_documentation
    from stackemic.adapters.starlette.documentation import (
        PACKAGE_REQUIREMENTS,
        create_documentation,
    )
    from stackemic.adapters.starlette.runtime import build_runtime

    http_route = conformance_route_spec(
        method="GET", path="/items/{item_id}", method_name="read_item"
    )
    websocket_route = conformance_route_spec(
        method="WEBSOCKET", path="/events", method_name="events"
    )
    from stackemic.core.contracts.config import RouteSpec

    websocket_route = RouteSpec(
        id=websocket_route.id,
        owner=websocket_route.owner,
        method_name=websocket_route.method_name,
        path=websocket_route.path,
        http_method="WEBSOCKET",
        doc={"description": "Receive configured events", "tags": ["events"]},
    )
    ctx = conformance_context(
        (http_route, websocket_route),
        executor=object(),
        adapter_name="starlette",
        output_name="http",
        backend_name="starlette",
    )
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/items/{item_id}": {
                "get": {
                    "operationId": "readItem",
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        },
                        {"name": "filter", "in": "query", "schema": {"type": "string"}},
                        {"name": "filter", "in": "header", "schema": {"type": "string"}},
                        {"name": "filter", "in": "cookie", "schema": {"type": "string"}},
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Body"}},
                            "application/xml": {"schema": {"type": "string"}},
                        },
                    },
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Item"}
                                }
                            }
                        }
                    },
                }
            },
            "/not-registered": {"get": {"operationId": "ignored", "responses": {}}},
        },
        "components": {
            "schemas": {
                "Item": {
                    "type": "object",
                    "properties": {"related": {"$ref": "#/components/schemas/Related"}},
                },
                "Related": {"type": "string"},
                "Body": {"type": "object", "properties": {"name": {"type": "string"}}},
                "Unrelated": {"type": "object"},
            }
        },
    }
    context = AdapterDocumentationContext(
        artifacts={},
        openapi=openapi,
        route_endpoint_ids={http_route.id: "endpoint-read", websocket_route.id: "endpoint-events"},
        runtime_origin="https://api.example.test",
        plugin_applications={},
    )
    native_app = build_runtime(ctx)
    contribution = create_documentation(ctx, native_app)
    result = contribution.project(context)
    document = validate_adapter_documentation(
        result.document,
        output_name="http",
        adapter_name="starlette",
        route_endpoint_ids=context.route_endpoint_ids,
        plugin_ids=(),
    )

    assert PACKAGE_REQUIREMENTS == [
        {"distribution": "stackemic-core", "version_specifier": RELEASE_LINE},
        {"distribution": "starlette", "version_specifier": ">=1.10.0,<2"},
        {"distribution": "python-multipart", "version_specifier": ">=0.0.33,<1"},
    ]
    with open(Path(__file__).parents[2] / "pyproject.toml", "rb") as package_file:
        dependencies = tomllib.load(package_file)["project"]["dependencies"]
    assert {p["distribution"] + p["version_specifier"] for p in PACKAGE_REQUIREMENTS} == set(
        dependencies
    )
    entities = {entity["kind"]: entity for entity in document["entities"]}
    assert set(entities) == {"http.operation", "websocket.channel"}
    operation = entities["http.operation"]
    assert operation["route_id"] == http_route.id
    assert operation["native_contract"]["operation"] == openapi["paths"]["/items/{item_id}"]["get"]
    assert operation["native_contract"]["components"] == {
        "schemas": {
            name: openapi["components"]["schemas"][name] for name in ("Item", "Related", "Body")
        }
    }
    parameters = operation["input_schema"]["properties"]["parameters"]["properties"]
    assert parameters["path"]["properties"]["item_id"]["type"] == "string"
    assert parameters["query"]["properties"]["filter"]["type"] == "string"
    assert parameters["header"]["properties"]["filter"]["type"] == "string"
    assert parameters["cookie"]["properties"]["filter"]["type"] == "string"
    assert "anyOf" in operation["input_schema"]["properties"]["body"]
    assert operation["input_schema"]["components"] == {
        "schemas": {"Body": openapi["components"]["schemas"]["Body"]}
    }
    assert operation["output_schema"]["components"] == {
        "schemas": {name: openapi["components"]["schemas"][name] for name in ("Item", "Related")}
    }
    assert operation["output_schema"]["$ref"] == "#/components/schemas/Item"
    assert set(operation["native_contract"]["components"]["schemas"]) == {"Body", "Item", "Related"}
    assert (
        operation["native_contract"]["operation"]["parameters"]
        == openapi["paths"]["/items/{item_id}"]["get"]["parameters"]
    )
    assert entities["websocket.channel"]["native_contract"]["path"] == "/events"
    assert entities["websocket.channel"]["native_contract"]["route"]["http_method"] == "WEBSOCKET"
    assert all(
        "/not-registered" not in entity["native_contract"].get("path", "")
        for entity in document["entities"]
    )
    assert result.document["entities"]


def test_http_documentation_preserves_required_parameter_groups() -> None:
    from jsonschema import Draft202012Validator
    from stackemic.adapters.starlette.documentation import _input_schema

    schema = _input_schema(
        {
            "parameters": [
                {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
                {"name": "page", "in": "query", "required": True, "schema": {"type": "integer"}},
                {"name": "trace", "in": "header", "schema": {"type": "string"}},
            ],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": {"type": "object"}}},
            },
        }
    )
    assert schema is not None
    validator = Draft202012Validator(schema)

    assert not validator.is_valid({})
    assert not validator.is_valid({"body": {}})
    assert not validator.is_valid({"parameters": {}, "body": {}})
    assert not validator.is_valid({"parameters": {"path": {"item_id": "x"}}, "body": {}})
    assert not validator.is_valid({"parameters": {"query": {"page": 1}}, "body": {}})
    assert validator.is_valid(
        {"parameters": {"path": {"item_id": "x"}, "query": {"page": 1}}, "body": {}}
    )
    assert set(schema["required"]) == {"parameters", "body"}

    optional_schema = _input_schema(
        {"parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}]}
    )
    assert optional_schema is not None
    assert Draft202012Validator(optional_schema).is_valid({})


def test_http_documentation_matches_openapi_path_converter() -> None:
    from stackemic.adapters.starlette.documentation import _operation

    operation = {"operationId": "read_path"}
    openapi = {"paths": {"/items/{item_id}": {"get": operation}}}

    assert _operation(openapi, "GET", "/items/{item_id:path}") is operation
