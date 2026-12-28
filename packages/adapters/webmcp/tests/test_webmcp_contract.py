from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.plugins.sdk.client_surfaces import ClientSurfaceContext


def _route(owner: str, method: str, *, path: str = "/items", route_id: str | None = None):
    return SimpleNamespace(
        owner=owner,
        method_name=method,
        id=route_id or f"{owner}.{method}",
        path=path,
        http_method="GET",
        application_id=None,
        stack_scope_id=None,
        doc={"tags": ["catalog"]},
    )


def _endpoint(endpoint_id: str, **overrides):
    return {
        "id": endpoint_id,
        "method": "GET",
        "summary": None,
        "description": None,
        "response_transport": "json",
        "success_status": "200",
        **overrides,
    }


def test_documentation_uses_final_client_surface_tools() -> None:
    import tomllib
    from copy import deepcopy
    from pathlib import Path

    from stackemic.adapters.sdk import AdapterDocumentationContext, AdapterDocumentationError
    from stackemic.adapters.webmcp.adapter import WebMCPSurface, WebMCPSurfaces
    from stackemic.adapters.webmcp.documentation import PACKAGE_REQUIREMENTS, create_documentation
    from stackemic.adapters.webmcp.projection import project_webmcp_surfaces

    names = ("read", "inputless", "sse", "binary", "nocontent", "unsupported", "disabled", "absent")
    routes = tuple(_route("Item", name) for name in names)
    routes[5].http_method = "TRACE"
    endpoints = {
        f"Item_{name}": _endpoint(
            f"Item_{name}", request_schema=None, response_schema={"type": "object"}
        )
        for name in names
        if name != "absent"
    }
    endpoints["Item_read"]["request_schema"] = False
    endpoints["Item_read"]["query_params"] = ["filter"]
    endpoints["Item_read"]["query_param_schemas"] = {"filter": {"type": "string"}}
    endpoints["Item_read"]["required_query_params"] = ["filter"]
    endpoints["Item_sse"]["response_transport"] = "sse"
    endpoints["Item_binary"]["response_transport"] = "binary"
    endpoints["Item_nocontent"]["success_status"] = "204"
    overrides = {
        route.id: {"enabled": False} if route.method_name == "disabled" else {} for route in routes
    }
    spec = WebMCPSurface(name="tools", route_ids=tuple(overrides), overrides=overrides)
    empty = WebMCPSurface(name="empty", route_ids=(), overrides={})
    ctx = SimpleNamespace(output_name="webmcp", adapter_name="webmcp", routes=routes)
    registry = WebMCPSurfaces(ctx)
    registry._surfaces.update(tools=spec, empty=empty)
    final = project_webmcp_surfaces(
        ClientSurfaceContext(routes=routes, endpoints=endpoints), (spec, empty)
    )
    final["surfaces"]["tools"]["tools"][0]["name"] = "final.name"
    artifacts = {"endpoints": endpoints, "schemas": {}, "client_surfaces": {"webmcp": final}}
    route_ids = {route.id: f"Item_{route.method_name}" for route in routes}

    def context(payload=artifacts, mapping=route_ids):
        return AdapterDocumentationContext(
            artifacts=payload,
            openapi={},
            route_endpoint_ids=mapping,
            runtime_origin=None,
            plugin_applications={},
        )

    contribution = create_documentation(ctx, registry)
    document = contribution.project(context()).document
    dependencies = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())[
        "project"
    ]["dependencies"]
    assert {
        package["distribution"] + package["version_specifier"] for package in PACKAGE_REQUIREMENTS
    } == set(dependencies)
    assert len(document["entities"]) == 2
    assert {e["name"] for e in document["entities"]} == {
        t["name"] for t in final["surfaces"]["tools"]["tools"]
    }
    assert all(
        e["native_contract"] in final["surfaces"]["tools"]["tools"] for e in document["entities"]
    )
    read_entity = next(e for e in document["entities"] if e["route_id"] == "Item.read")
    assert read_entity["input_schema"]["properties"]["filter"] == {"type": "string"}
    assert read_entity["input_schema"]["required"] == ["filter"]
    assert (
        next(e for e in document["entities"] if e["route_id"] == "Item.inputless")["input_schema"]
        is None
    )
    surface = next(s for s in document["surfaces"] if s["name"] == "tools")
    reasons = {r["evidence"] for r in surface["requirements"] if r["id"].startswith("eligibility:")}
    assert reasons == {
        "unsupported-response-transport",
        "no-content-response",
        "unsupported-http-method",
        "disabled",
        "endpoint-not-in-artifact",
    }
    assert next(s for s in document["surfaces"] if s["name"] == "empty")["entity_ids"] == []
    assert any(
        r["status"] == "unknown" for r in document["requirements"] if r["kind"] == "capability"
    )
    invalid = deepcopy(artifacts)
    invalid["client_surfaces"]["webmcp"]["surfaces"]["tools"]["tools"][0]["endpoint_id"] = "missing"
    with pytest.raises(AdapterDocumentationError) as caught:
        contribution.project(context(invalid))
    assert caught.value.code == "ADAPTER_DOCUMENTATION_REFERENCE"
    ambiguous = {**route_ids, "Item.absent": final["surfaces"]["tools"]["tools"][0]["endpoint_id"]}
    with pytest.raises(AdapterDocumentationError) as caught:
        contribution.project(context(mapping=ambiguous))
    assert caught.value.code == "ADAPTER_DOCUMENTATION_REFERENCE"


def test_documentation_schemas_embed_only_referenced_components() -> None:
    from stackemic.adapters.sdk import AdapterDocumentationContext
    from stackemic.adapters.webmcp.adapter import WebMCPSurface, WebMCPSurfaces
    from stackemic.adapters.webmcp.documentation import create_documentation
    from stackemic.adapters.webmcp.projection import project_webmcp_surfaces

    routes = (_route("Item", "read"),)
    endpoint = _endpoint(
        "Item_read",
        request_schema={"$ref": "#/components/schemas/Body"},
        response_schema={"$ref": "#/components/schemas/Item"},
    )
    schemas = {
        "Body": {"type": "object"},
        "Item": {"properties": {"related": {"$ref": "#/components/schemas/Related"}}},
        "Related": {"type": "string"},
        "Unrelated": {"type": "object"},
    }
    spec = WebMCPSurface(name="tools", route_ids=(routes[0].id,), overrides={routes[0].id: {}})
    ctx = SimpleNamespace(output_name="webmcp", adapter_name="webmcp", routes=routes)
    registry = WebMCPSurfaces(ctx)
    registry._surfaces.update(tools=spec)
    endpoints = {"Item_read": endpoint}
    final = project_webmcp_surfaces(
        ClientSurfaceContext(routes=routes, endpoints=endpoints), (spec,)
    )
    artifacts = {"endpoints": endpoints, "schemas": schemas, "client_surfaces": {"webmcp": final}}
    context = AdapterDocumentationContext(
        artifacts=artifacts,
        openapi={},
        route_endpoint_ids={routes[0].id: "Item_read"},
        runtime_origin=None,
        plugin_applications={},
    )

    entity = create_documentation(ctx, registry).project(context).document["entities"][0]

    assert entity["input_schema"]["components"] == {"schemas": {"Body": schemas["Body"]}}
    assert entity["output_schema"]["components"] == {
        "schemas": {name: schemas[name] for name in ("Item", "Related")}
    }


def test_webmcp_adapter_requires_http_output() -> None:
    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.adapters.webmcp import WebMCPAdapter
    from stackemic.tooling.testing.helpers import testing_database_for

    class Item(Stack(BaseModel)):
        __tablename__ = "webmcp_requires_http_item"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "webmcp-needs-http",
        stacks=[Item],
        database=testing_database_for([Item]),
        adapters=[WebMCPAdapter()],
    )
    with pytest.raises(ValueError, match="HTTP adapter"):
        api.webmcp.surface("public", endpoints=["Item.list"])


def test_webmcp_adapter_publishes_named_client_surface_with_shared_selection() -> None:
    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.adapters.webmcp import WebMCPAdapter
    from stackemic.tooling.testing.helpers import testing_database_for

    class User(Stack(BaseModel)):
        __tablename__ = "webmcp_adapter_user"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "webmcp-adapter",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), WebMCPAdapter()],
    )
    assert api.outputs["webmcp"].kind == "client"
    surface = api.webmcp.surface(
        "sales", endpoints=["User.list"], extend={"User.list": {"name": "sales.users"}}
    )
    contribution = api.outputs["webmcp"].client_surfaces()[0]
    payload = contribution.project(
        ClientSurfaceContext(
            routes=api.adapter_contexts["webmcp"].routes,
            endpoints={"User_list": _endpoint("User_list")},
        ),
        contribution.specs,
    )
    assert surface.name == "sales"
    from stackemic.adapters.sdk import adapter_application_for_target

    registered = adapter_application_for_target(api, surface)
    assert registered is not None
    assert registered.interface_name == "webmcp"
    assert registered.surface_name == "sales"
    assert payload["surfaces"]["sales"]["tools"][0]["name"] == "sales.users"
    with pytest.raises(ValueError, match="already defined"):
        api.webmcp.surface("sales", endpoints=["User.list"])
    with pytest.raises(ValueError, match="not selected"):
        api.webmcp.surface("empty", endpoints=[], extend={"User.list": {"name": "users"}})
    with pytest.raises(TypeError, match="unsupported option 'access'"):
        api.webmcp.surface(
            "unsafe", endpoints=["User.list"], extend={"User.list": {"access": "public"}}
        )
    with pytest.raises(TypeError, match="unknown option 'command'"):
        api.webmcp.surface(
            "cli", endpoints=["User.list"], extend={"User.list": {"command": "users list"}}
        )
    with pytest.raises(ValueError, match="tool name"):
        api.webmcp.surface(
            "invalid-name", endpoints=["User.list"], extend={"User.list": {"name": "bad/name"}}
        )
    with pytest.raises(ValueError, match="description"):
        api.webmcp.surface(
            "invalid-description",
            endpoints=["User.list"],
            extend={"User.list": {"description": ""}},
        )
    assert api.webmcp.surface("none", endpoints=[]).route_ids == ()


@pytest.mark.parametrize("surface", ["", "bad/name", "bad space"])
def test_webmcp_adapter_rejects_unsafe_surface(surface: str) -> None:
    from stackemic.adapters.webmcp.adapter import _validate_surface_name

    with pytest.raises(ValueError):
        _validate_surface_name(surface)


def test_webmcp_projection_has_strict_shape() -> None:
    from stackemic.adapters.webmcp import WebMCPSurface
    from stackemic.adapters.webmcp.projection import project_webmcp_surfaces

    result = project_webmcp_surfaces(
        ClientSurfaceContext(
            routes=(_route("User", "List"),),
            endpoints={
                "User.List": {
                    "id": "User.List",
                    "method": "GET",
                    "summary": "List users",
                    "description": None,
                    "response_transport": "json",
                }
            },
        ),
        (WebMCPSurface(name="default", route_ids=("User.List",), overrides={"User.List": {}}),),
    )
    assert result == {
        "version": 1,
        "surfaces": {
            "default": {
                "tools": [
                    {
                        "endpoint_id": "User.List",
                        "name": "User.List",
                        "title": "List users",
                        "description": "List users",
                    }
                ]
            }
        },
    }


def test_webmcp_projection_selects_only_authored_route_ids() -> None:
    from stackemic.adapters.webmcp import WebMCPSurface
    from stackemic.adapters.webmcp.projection import project_webmcp_surfaces

    first = _route("First", "list")
    first.stack_scope_id = "first"
    first.application_id = "billing"
    second = _route("Second", "list")
    second.stack_scope_id = "second"
    second.application_id = "billing"
    root = _route("Root", "list")
    root.stack_scope_id = "root"
    root.application_id = None
    result = project_webmcp_surfaces(
        ClientSurfaceContext(
            routes=(first, second, root),
            endpoints={
                "First_list": _endpoint("First_list"),
                "Second_list": _endpoint("Second_list"),
                "Root_list": _endpoint("Root_list"),
            },
        ),
        (WebMCPSurface(name="scoped", route_ids=("First.list",), overrides={"First.list": {}}),),
    )

    tools = result["surfaces"]["scoped"]["tools"]
    assert [tool["endpoint_id"] for tool in tools] == ["First_list"]


def test_webmcp_projection_reuses_route_generator_and_filters_ineligible_tools() -> None:
    from stackemic.adapters.webmcp import WebMCPSurface
    from stackemic.adapters.webmcp.projection import project_webmcp_surfaces

    routes = (
        _route("Data", "read"),
        _route("Data", "stream"),
        _route("Data", "download"),
        _route("Data", "remove"),
    )
    result = project_webmcp_surfaces(
        ClientSurfaceContext(
            routes=routes,
            endpoints={
                "Data_read": _endpoint("Data_read"),
                "Data_stream": _endpoint("Data_stream", response_transport="sse"),
                "Data_download": _endpoint("Data_download", response_transport="binary"),
                "Data_remove": _endpoint("Data_remove", success_status="204"),
            },
        ),
        (
            WebMCPSurface(
                name="public",
                route_ids=tuple(route.id for route in routes),
                overrides={route.id: {} for route in routes},
            ),
            WebMCPSurface(
                name="admin",
                route_ids=tuple(route.id for route in routes),
                overrides={route.id: {} for route in routes},
                namespace="admin",
            ),
        ),
    )

    assert [tool["name"] for tool in result["surfaces"]["public"]["tools"]] == ["Data.read"]
    assert [tool["name"] for tool in result["surfaces"]["admin"]["tools"]] == ["admin.Data.read"]


def test_webmcp_validator_rejects_duplicate_tools() -> None:
    from stackemic.adapters.webmcp.artifacts import validate_webmcp_artifact

    tool = {
        "endpoint_id": "Health.check",
        "name": "Health.check",
        "title": None,
        "description": "Invoke Health.check.",
    }
    with pytest.raises(ValueError, match="Duplicate WebMCP tool name"):
        validate_webmcp_artifact(
            {"version": 1, "surfaces": {"default": {"tools": [tool, dict(tool)]}}},
            {"Health.check": _endpoint("Health.check")},
        )


def test_webmcp_select_keeps_only_the_tools_of_the_selected_endpoints() -> None:
    from copy import deepcopy

    from stackemic.adapters.webmcp.projection import select_webmcp_surfaces

    payload = {
        "version": 1,
        "surfaces": {
            "admin": {
                "tools": [
                    {"endpoint_id": "Task_list", "name": "Task.list"},
                    {"endpoint_id": "Note_list", "name": "Note.list"},
                ]
            },
            "notes": {"tools": [{"endpoint_id": "Note_list", "name": "Note.list"}]},
        },
    }
    original = deepcopy(payload)

    selected = select_webmcp_surfaces(payload, frozenset({"Task_list"}))

    assert selected == {
        "version": 1,
        "surfaces": {"admin": {"tools": [{"endpoint_id": "Task_list", "name": "Task.list"}]}},
    }
    assert payload == original
    assert select_webmcp_surfaces(payload, frozenset({"Other_get"})) is None


def test_webmcp_contribution_supplies_its_select_function() -> None:
    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.adapters.webmcp import WebMCPAdapter
    from stackemic.adapters.webmcp.projection import select_webmcp_surfaces
    from stackemic.tooling.testing.helpers import testing_database_for

    class Ticket(Stack(BaseModel)):
        __tablename__ = "webmcp_select_ticket"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "webmcp-select",
        stacks=[Ticket],
        database=testing_database_for([Ticket]),
        adapters=[StarletteAdapter(), WebMCPAdapter()],
    )
    api.webmcp.surface("desk", endpoints=["Ticket.list"])

    assert api.outputs["webmcp"].client_surfaces()[0].select is select_webmcp_surfaces
