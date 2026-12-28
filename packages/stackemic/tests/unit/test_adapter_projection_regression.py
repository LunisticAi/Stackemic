from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk.documentation import adapter_documentation_id
from stackemic.adapters.sdk.exposure import AdapterRouteExposure
from stackemic.adapters.sdk.output import AdapterOutput
from stackemic.adapters.sdk.projection import AdapterProjection
from stackemic.runtime.devtools.topology.builder import build_runtime_topology

from packages.stackemic.tests.conftest import make_test_documentation_contribution


class _UnavailableAdapterRegistry:
    def get(self, *_args, **_kwargs):
        raise AssertionError("Topology must not call back into built adapter objects.")


def _document(output_name: str, adapter_name: str, surfaces: list[dict], entities: list[dict]):
    return {
        "version": 1,
        "output_name": output_name,
        "adapter_name": adapter_name,
        "title": f"{adapter_name} docs",
        "description": "Test adapter documentation.",
        "status": "configured",
        "catalog_scope": "managed",
        "packages": [],
        "requirements": [],
        "surfaces": surfaces,
        "entities": entities,
    }


def _entity(output: str, surface_name: str, kind: str, route_id: str, native: dict):
    surface_id = adapter_documentation_id(output, surface_name)
    if kind == "http.operation":
        native_identity = f"{native['method']} {native['path']}"
    else:
        native_identity = native["name"]
    entity_id = adapter_documentation_id(output, surface_name, kind, native_identity)
    return entity_id, {
        "id": entity_id,
        "surface_id": surface_id,
        "route_id": route_id,
        "kind": kind,
        "origin": "endpoint",
        "name": native_identity,
        "title": native.get("title"),
        "description": "Test entity.",
        "enabled": True,
        "requirements": [],
        "input_schema": None,
        "output_schema": None,
        "schema_source": "native",
        "native_contract": native,
        "examples": [],
    }


def _surface(output: str, name: str, interface: str, entity_ids: list[str]):
    return {
        "id": adapter_documentation_id(output, name),
        "name": name,
        "interface": interface,
        "description": "Test surface.",
        "status": "configured",
        "transports": [],
        "requirements": [],
        "entity_ids": entity_ids,
    }


def _http_entity(output: str, route_id: str = "route-1"):
    entity_id, entity = _entity(
        output,
        "default",
        "http.operation",
        route_id,
        {"method": "GET", "path": "/items", "operation": {}, "components": {}},
    )
    return entity_id, entity


def _instance(exposures: tuple[AdapterRouteExposure, ...], output_names: tuple[str, ...]):
    from stackemic.core.contracts.config import RouteSpec

    route = RouteSpec(
        id="route-1", owner="Item", method_name="read", path="/items", http_method="GET"
    )
    outputs = {
        name: AdapterOutput(
            name=name,
            adapter_name=name,
            kind="server",
            target=object(),
            context=object(),
            is_primary=(name == output_names[0]),
            documentation=make_test_documentation_contribution(name, name),
            projection=AdapterProjection(
                routes=tuple(exposure for exposure in exposures if exposure.output_name == name)
            ),
        )
        for name in output_names
    }
    return SimpleNamespace(
        outputs=outputs,
        adapters=_UnavailableAdapterRegistry(),
        config=SimpleNamespace(iter_routes=lambda: (route,)),
        _plugin_manager=SimpleNamespace(describe_applications=lambda: ()),
        apps={},
        primary_adapter_name=output_names[0],
    )


def _exposure(output: str, entity_id: str, *, surface: str = "default"):
    return AdapterRouteExposure(
        route_id="route-1",
        output_name=output,
        adapter_name=output,
        surface_name=surface,
        transport="http",
        visible=True,
        kind="route",
        name="GET /items",
        metadata={"documentation_entity_id": entity_id},
    )


def test_topology_projects_strict_document_references_without_adapter_callbacks():
    entity_id, entity = _http_entity("public")
    document = _document(
        "public", "public", [_surface("public", "default", "http", [entity_id])], [entity]
    )
    exposure = _exposure("public", entity_id)
    instance = _instance((exposure,), ("public",))

    topology = build_runtime_topology(
        instance,
        adapter_documents={"public": document},
        additional_exposures={},
        plugin_applications=(),
    )

    assert topology["adapter_documents"]["public"] == document
    endpoint = topology["endpoint_exposure"]["Item_read"]["public"][0]
    assert endpoint["surface_name"] == "default"
    assert endpoint["kind"] == "route"
    assert endpoint["metadata"]["documentation_entity_id"] == entity_id


@pytest.mark.parametrize(
    "change",
    [{"route_id": "missing"}, {"output_name": "private"}, {"adapter_name": "fastmcp"}],
)
def test_stored_exposures_keep_route_and_output_ownership_checks(change):
    entity_id, entity = _http_entity("public")
    document = _document(
        "public", "public", [_surface("public", "default", "http", [entity_id])], [entity]
    )
    exposure = AdapterRouteExposure(
        route_id="route-1",
        output_name="public",
        adapter_name="public",
        surface_name="default",
        transport="http",
        visible=True,
        kind="http.operation",
        name="GET /items",
        metadata={"documentation_entity_id": entity_id},
    )
    exposure = AdapterRouteExposure(**{**exposure.__dict__, **change})
    instance = _instance((), ("public",))
    output = instance.outputs["public"]
    instance.outputs["public"] = replace(output, projection=AdapterProjection(routes=(exposure,)))
    with pytest.raises((TypeError, ValueError)):
        build_runtime_topology(
            instance,
            adapter_documents={"public": document},
            additional_exposures={},
            plugin_applications=(),
        )


@pytest.mark.parametrize("visible", [True, False])
def test_exposure_reference_must_resolve_to_canonical_document_entity(visible):
    from dataclasses import replace

    entity_id, entity = _http_entity("public")
    document = _document(
        "public", "public", [_surface("public", "default", "http", [entity_id])], [entity]
    )
    exposure = replace(_exposure("public", "invented-entity"), visible=visible)

    with pytest.raises((TypeError, ValueError)):
        build_runtime_topology(
            _instance((exposure,), ("public",)),
            adapter_documents={"public": document},
            additional_exposures={},
            plugin_applications=(),
        )


def test_named_server_preserves_multiple_roles_and_surface_exposures():
    tool_id, tool = _entity(
        "fastmcp",
        "billing",
        "mcp.tool",
        "route-1",
        {"name": "invoice_lookup", "inputSchema": {"type": "object"}},
    )
    prompt_id, prompt = _entity(
        "fastmcp", "billing", "mcp.prompt", "route-1", {"name": "invoice_lookup", "arguments": []}
    )
    surface = _surface("fastmcp", "billing", "mcp", [tool_id, prompt_id])
    document = _document("fastmcp", "fastmcp", [surface], [tool, prompt])
    exposures = tuple(
        AdapterRouteExposure(
            route_id="route-1",
            output_name="fastmcp",
            adapter_name="fastmcp",
            surface_name="billing",
            transport="mcp",
            visible=True,
            kind={"mcp.tool": "tool", "mcp.prompt": "prompt"}[entity["kind"]],
            name=entity["name"],
            metadata={"documentation_entity_id": entity["id"]},
        )
        for entity in (tool, prompt)
    )
    topology = build_runtime_topology(
        _instance(exposures, ("fastmcp",)),
        adapter_documents={"fastmcp": document},
        additional_exposures={},
        plugin_applications=(),
    )

    route_exposures = topology["endpoint_exposure"]["Item_read"]["fastmcp"]
    assert {(row["surface_name"], row["kind"]) for row in route_exposures} == {
        ("billing", "tool"),
        ("billing", "prompt"),
    }
    assert {row["metadata"]["documentation_entity_id"] for row in route_exposures} == {
        tool_id,
        prompt_id,
    }
