"""Strict JSON and ownership contract for adapter documentation."""

from __future__ import annotations

import json
from collections import UserDict
from copy import deepcopy
from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest
from stackemic.adapters.sdk import (
    AdapterDocumentationContext,
    AdapterDocumentationError,
    adapter_documentation_id,
    referenced_adapter_components,
    snapshot_adapter_json,
    validate_adapter_documentation,
)

OUTPUT = "http"
ADAPTER = "starlette"
ROUTE = "route-1"
SURFACE_ID = adapter_documentation_id(OUTPUT, "default")
ENTITY_ID = adapter_documentation_id(OUTPUT, "default", "http.operation", "GET /items")


def _document() -> dict[str, object]:
    return {
        "version": 1,
        "output_name": OUTPUT,
        "adapter_name": ADAPTER,
        "title": "HTTP API",
        "description": "Managed HTTP routes.",
        "status": "configured",
        "catalog_scope": "managed",
        "packages": [],
        "requirements": [],
        "surfaces": [
            {
                "id": SURFACE_ID,
                "name": "default",
                "interface": "http",
                "description": "HTTP routes.",
                "status": "configured",
                "transports": [
                    {
                        "kind": "http",
                        "path": "/items",
                        "url_template": "{base_url}/items",
                        "command_template": None,
                    }
                ],
                "requirements": [],
                "entity_ids": [ENTITY_ID],
            }
        ],
        "entities": [
            {
                "id": ENTITY_ID,
                "surface_id": SURFACE_ID,
                "route_id": ROUTE,
                "kind": "http.operation",
                "origin": "endpoint",
                "name": "GET /items",
                "title": None,
                "description": "List items.",
                "enabled": True,
                "requirements": [],
                "input_schema": {"type": "object"},
                "output_schema": {"$ref": "https://schemas.example/Item.json#/$defs/Item"},
                "schema_source": "native",
                "native_contract": {
                    "method": "GET",
                    "path": "/items",
                    "operation": {
                        "operationId": "listItems",
                        "parameters": [{"name": "cursor", "in": "query", "required": False}],
                    },
                    "components": {"schemas": {"Item": {"type": "object"}}},
                },
                "examples": [],
            }
        ],
    }


def _validate(document: object) -> dict[str, object]:
    return validate_adapter_documentation(
        document,
        output_name=OUTPUT,
        adapter_name=ADAPTER,
        route_endpoint_ids={ROUTE: "endpoint-1"},
        plugin_ids={"auth-plugin"},
    )


def _replace_entity(document: dict[str, object], **changes: object) -> None:
    entities = document["entities"]
    assert isinstance(entities, list)
    entities[0].update(changes)  # type: ignore[union-attr]


def test_public_sdk_contract_is_exported() -> None:
    from stackemic.adapters.sdk import (
        AdapterDocumentationContribution,
        AdapterDocumentationResult,
    )

    assert AdapterDocumentationContribution
    assert AdapterDocumentationResult


def test_documentation_module_supports_declared_python_310_syntax() -> None:
    import ast
    from pathlib import Path

    from stackemic.adapters.sdk import documentation

    ast.parse(Path(documentation.__file__).read_text(), feature_version=(3, 10))


def test_valid_document_returns_fresh_normalized_json_snapshot() -> None:
    source = _document()

    validated = _validate(source)

    assert validated == source
    assert validated is not source
    assert validated["surfaces"] is not source["surfaces"]
    assert validated["entities"] is not source["entities"]
    assert validated["entities"][0] is not source["entities"][0]  # type: ignore[index]
    assert validated["entities"][0]["output_schema"]["$ref"].startswith(  # type: ignore[index]
        "https://schemas.example/"
    )


def test_document_arrays_sort_by_stable_identity_but_native_arrays_keep_order() -> None:
    document = _document()
    second_surface_id = adapter_documentation_id(OUTPUT, "zeta")
    second_entity_id = adapter_documentation_id(OUTPUT, "zeta", "http.operation", "POST /items")
    document["packages"] = [
        {"distribution": "zeta", "version_specifier": ">=1"},
        {"distribution": "alpha", "version_specifier": ">=2"},
    ]
    document["requirements"] = [
        {
            "id": "z-requirement",
            "kind": "capability",
            "title": "Z",
            "description": "Z",
            "required": False,
            "status": "unknown",
            "evidence": None,
            "remediation": None,
            "plugin_ids": [],
        },
        {
            "id": "a-requirement",
            "kind": "capability",
            "title": "A",
            "description": "A",
            "required": False,
            "status": "unknown",
            "evidence": None,
            "remediation": None,
            "plugin_ids": [],
        },
    ]
    surface = document["surfaces"][0]  # type: ignore[index]
    surface["entity_ids"] = [ENTITY_ID]
    document["surfaces"].append(  # type: ignore[union-attr]
        {
            "id": second_surface_id,
            "name": "zeta",
            "interface": "http",
            "description": "Second surface.",
            "status": "configured",
            "transports": [],
            "requirements": [],
            "entity_ids": [second_entity_id],
        }
    )
    second_entity = deepcopy(document["entities"][0])  # type: ignore[index]
    second_entity.update(
        id=second_entity_id,
        surface_id=second_surface_id,
        name="POST /items",
        native_contract={
            **second_entity["native_contract"],
            "method": "POST",
            "operation": {"operationId": "createItem", "responses": ["201", "400"]},
        },
        examples=[
            {"title": "second", "language": "text", "code": "two", "placeholders": ["b", "a"]},
            {"title": "first", "language": "text", "code": "one", "placeholders": []},
        ],
    )
    document["entities"].append(second_entity)  # type: ignore[union-attr]

    normalized = _validate(document)

    assert [item["distribution"] for item in normalized["packages"]] == ["alpha", "zeta"]  # type: ignore[index]
    assert [item["id"] for item in normalized["requirements"]] == ["a-requirement", "z-requirement"]  # type: ignore[index]
    assert [item["id"] for item in normalized["surfaces"]] == sorted(  # type: ignore[index]
        [SURFACE_ID, second_surface_id]
    )
    assert [item["id"] for item in normalized["entities"]] == sorted(  # type: ignore[index]
        [ENTITY_ID, second_entity_id]
    )
    by_id = {item["id"]: item for item in normalized["entities"]}  # type: ignore[index]
    assert by_id[second_entity_id]["examples"][0]["title"] == "second"
    assert by_id[second_entity_id]["examples"][0]["placeholders"] == ["a", "b"]
    assert by_id[second_entity_id]["native_contract"]["operation"]["responses"] == ["201", "400"]


def test_snapshot_clones_only_explicit_json_and_read_only_containers() -> None:
    nested = {"items": [1, {"enabled": True}], "null": None}
    frozen = MappingProxyType({"nested": MappingProxyType(nested)})

    result = snapshot_adapter_json(frozen, output_name=OUTPUT, path="$.document")

    assert result == {"nested": {"items": [1, {"enabled": True}], "null": None}}
    assert type(result) is dict
    assert type(result["nested"]["items"]) is list
    nested["items"].append("later")
    assert result["nested"]["items"] == [1, {"enabled": True}]


def test_referenced_components_keep_only_the_transitive_schema_closure() -> None:
    components = MappingProxyType(
        {
            "schemas": MappingProxyType(
                {
                    "Item": {
                        "properties": {"tags": {"items": {"$ref": "#/components/schemas/Tag"}}}
                    },
                    "Tag": {"properties": {"owner": {"$ref": "#/components/schemas/Item"}}},
                    "a/b~c": {"type": "string"},
                    "Nested": {"properties": {"id": {"type": "integer"}}},
                    "Unrelated": {"type": "object"},
                }
            ),
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
        }
    )
    schema = {
        "anyOf": [
            {"$ref": "#/components/schemas/Item"},
            {"$ref": "#/components/schemas/a~1b~0c"},
            {"$ref": "#/components/schemas/Nested/properties/id"},
            {"$ref": "#/components/schemas/Missing"},
        ]
    }

    result = referenced_adapter_components(components, schema, None, True)

    assert result == {
        "schemas": {
            "Item": components["schemas"]["Item"],
            "Tag": components["schemas"]["Tag"],
            "a/b~c": {"type": "string"},
            "Nested": {"properties": {"id": {"type": "integer"}}},
        },
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
    }
    assert type(result["schemas"]["Item"]) is dict
    result["schemas"]["Item"]["properties"].clear()
    assert components["schemas"]["Item"]["properties"]


def test_referenced_components_follow_references_from_retained_sections() -> None:
    components = {
        "schemas": {"Problem": {"type": "object"}, "Unrelated": {"type": "object"}},
        "responses": {
            "Error": {
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/Problem"}}
                }
            }
        },
    }

    assert referenced_adapter_components(components, {"type": "string"}) == {
        "schemas": {"Problem": {"type": "object"}},
        "responses": components["responses"],
    }


def test_referenced_components_are_empty_without_references() -> None:
    components = {"schemas": {"Unrelated": {"type": "object"}}}

    assert referenced_adapter_components(components, {"type": "string"}) == {}
    assert referenced_adapter_components({}, {"$ref": "#/components/schemas/Item"}) == {}


@pytest.mark.parametrize(
    ("value", "path"),
    [
        (UserDict({"x": 1}), "$.value"),
        ({"x": object()}, "$.value.x"),
        ({"x": (float("nan"),)}, "$.value.x[0]"),
        ({1: "non-string key"}, "$.value"),
        ({"x": {"bad": {1, 2}}}, "$.value.x.bad"),
    ],
)
def test_snapshot_rejects_non_json_values_with_location(value: object, path: str) -> None:
    with pytest.raises(AdapterDocumentationError) as caught:
        snapshot_adapter_json(value, output_name=OUTPUT, path="$.value")

    assert caught.value.code == "ADAPTER_DOCUMENTATION_INVALID"
    assert caught.value.output_name == OUTPUT
    assert caught.value.path.startswith(path)


def test_context_deep_snapshots_and_freezes_all_inputs() -> None:
    artifacts = {"client_surfaces": {"tools": [{"name": "first"}]}}
    openapi = {"paths": {"/items": {"get": {"parameters": [{"name": "x"}]}}}}
    route_ids = {ROUTE: "endpoint-1"}
    plugin_apps = {"auth-plugin": {"scope": "app", "roles": ["reader"]}}

    context = AdapterDocumentationContext(
        artifacts=artifacts,
        openapi=openapi,
        route_endpoint_ids=route_ids,
        runtime_origin="https://runtime.example",
        plugin_applications=plugin_apps,
    )
    artifacts["client_surfaces"]["tools"][0]["name"] = "changed"
    openapi["paths"]["/items"]["get"]["parameters"].append({"name": "y"})
    route_ids[ROUTE] = "changed"
    plugin_apps["auth-plugin"]["roles"].append("writer")

    assert context.artifacts["client_surfaces"]["tools"][0]["name"] == "first"
    assert len(context.openapi["paths"]["/items"]["get"]["parameters"]) == 1
    assert context.route_endpoint_ids[ROUTE] == "endpoint-1"
    assert context.plugin_applications["auth-plugin"]["roles"] == ("reader",)
    with pytest.raises(TypeError):
        context.artifacts["client_surfaces"]["tools"][0]["name"] = "mutate"
    with pytest.raises(TypeError):
        context.plugin_applications["auth-plugin"]["scope"] = "mutate"
    with pytest.raises(FrozenInstanceError):
        context.runtime_origin = "https://other.example"  # type: ignore[misc]


def test_identity_uses_exact_json_string_tuple_encoding() -> None:
    parts = ("sortie/✓", "surface:default", "mcp.tool", "name/with:delimiters")

    assert adapter_documentation_id(*parts) == json.dumps(
        parts, ensure_ascii=False, separators=(",", ":")
    )


def test_distinct_mcp_roles_on_same_route_have_distinct_document_identity() -> None:
    tool_id = adapter_documentation_id(OUTPUT, "server", "mcp.tool", "lookup")
    prompt_id = adapter_documentation_id(OUTPUT, "server", "mcp.prompt", "lookup")
    assert tool_id != prompt_id


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d.update(extra="unknown envelope key"), "ADAPTER_DOCUMENTATION_INVALID"),
        (lambda d: d.update(version=2), "ADAPTER_DOCUMENTATION_INVALID"),
        (lambda d: d.update(status="ready"), "ADAPTER_DOCUMENTATION_INVALID"),
        (lambda d: d.update(output_name="other"), "ADAPTER_DOCUMENTATION_OWNERSHIP"),
        (
            lambda d: d["surfaces"].append(deepcopy(d["surfaces"][0])),
            "ADAPTER_DOCUMENTATION_OWNERSHIP",
        ),
        (
            lambda d: d["entities"].append(deepcopy(d["entities"][0])),
            "ADAPTER_DOCUMENTATION_OWNERSHIP",
        ),
        (
            lambda d: d["surfaces"][0].update(entity_ids=["dangling"]),
            "ADAPTER_DOCUMENTATION_REFERENCE",
        ),
        (
            lambda d: d["entities"][0].update(surface_id="missing-surface"),
            "ADAPTER_DOCUMENTATION_REFERENCE",
        ),
        (
            lambda d: d["entities"][0].update(route_id="missing-route"),
            "ADAPTER_DOCUMENTATION_REFERENCE",
        ),
        (
            lambda d: d["entities"][0].update(origin="native-local"),
            "ADAPTER_DOCUMENTATION_OWNERSHIP",
        ),
        (lambda d: d["entities"][0].update(kind="unknown.kind"), "ADAPTER_DOCUMENTATION_INVALID"),
        (
            lambda d: d["entities"][0].update(native_contract={"method": "GET", "path": "/items"}),
            "ADAPTER_DOCUMENTATION_INVALID",
        ),
    ],
)
def test_validator_rejects_invalid_shape_ownership_and_references(mutate, code: str) -> None:
    document = _document()
    mutate(document)

    with pytest.raises(AdapterDocumentationError) as caught:
        _validate(document)

    assert caught.value.code == code
    assert caught.value.output_name == OUTPUT
    assert caught.value.path.startswith("$")


def test_plugin_requirement_references_must_be_known() -> None:
    document = _document()
    document["requirements"] = [
        {
            "id": "auth",
            "kind": "plugin",
            "title": "Authentication",
            "description": "Authentication plugin is configured.",
            "required": True,
            "status": "satisfied",
            "evidence": None,
            "remediation": None,
            "plugin_ids": ["missing-plugin"],
        }
    ]

    with pytest.raises(AdapterDocumentationError) as caught:
        _validate(document)

    assert caught.value.code == "ADAPTER_DOCUMENTATION_REFERENCE"


def test_error_constructor_exposes_safe_contract_fields() -> None:
    error = AdapterDocumentationError(
        "ADAPTER_DOCUMENTATION_INVALID",
        output_name=OUTPUT,
        path="$.entities[0].native_contract",
        reason="native contract has invalid shape",
    )

    assert error.code == "ADAPTER_DOCUMENTATION_INVALID"
    assert error.output_name == OUTPUT
    assert error.path == "$.entities[0].native_contract"
    assert error.reason == "native contract has invalid shape"


def test_errors_never_disclose_rejected_value_or_its_repr() -> None:
    class SecretValue:
        def __repr__(self) -> str:
            return "PRIVATE-CREDENTIAL-9917"

    document = _document()
    _replace_entity(document, native_contract=SecretValue())

    with pytest.raises(AdapterDocumentationError) as caught:
        _validate(document)

    message = str(caught.value)
    assert "PRIVATE-CREDENTIAL-9917" not in message
    assert "PRIVATE-CREDENTIAL-9917" not in caught.value.reason
    assert caught.value.path == "$.entities[0].native_contract"


@pytest.mark.parametrize(
    ("kind", "identity", "native"),
    [
        (
            "websocket.channel",
            "/events",
            {"path": "/events", "direction": "bidirectional", "route": {"path": "/events"}},
        ),
        (
            "mcp.tool",
            "lookup",
            {
                "name": "lookup",
                "inputSchema": {"type": "object", "properties": {"token": {"type": "string"}}},
                "outputSchema": True,
                "_meta": {"public": True},
            },
        ),
        ("mcp.resource", "items://all", {"name": "all", "uri": "items://all"}),
        ("mcp.resource-template", "items://{id}", {"name": "item", "uriTemplate": "items://{id}"}),
        (
            "mcp.prompt",
            "lookup",
            {"name": "lookup", "arguments": [{"name": "id", "required": True}]},
        ),
        (
            "cli.command",
            '["items","show"]',
            {"path": ["items", "show"], "help": None, "parameters": [], "output_format": None},
        ),
        (
            "openapi.document",
            "/openapi.json",
            {
                "document_path": "/openapi.json",
                "dashboard_path": "/docs",
                "title": "API",
                "target_base_url": None,
            },
        ),
        (
            "webmcp.tool",
            "lookup",
            {"name": "lookup", "endpoint_id": "endpoint-1", "title": None, "description": "Lookup"},
        ),
    ],
)
def test_native_contract_minimum_fields_preserve_public_payload(kind, identity, native) -> None:
    document = _document()
    entity_id = adapter_documentation_id(OUTPUT, "default", kind, identity)
    document["surfaces"][0]["entity_ids"] = [entity_id]
    _replace_entity(
        document,
        id=entity_id,
        kind=kind,
        native_contract=native,
        input_schema=True,
        output_schema=False,
    )
    assert _validate(document)["entities"][0]["native_contract"] == native

    del document["entities"][0]["native_contract"][next(iter(native))]
    with pytest.raises(AdapterDocumentationError) as caught:
        _validate(document)
    assert caught.value.code == "ADAPTER_DOCUMENTATION_INVALID"


def test_snapshot_rejects_cycles_without_serialization_callbacks() -> None:
    value = {}
    value["cycle"] = value
    with pytest.raises(AdapterDocumentationError, match="ADAPTER_DOCUMENTATION_INVALID"):
        snapshot_adapter_json(value)


def test_retired_adapter_documentation_contract_is_absent() -> None:
    from dataclasses import fields
    from pathlib import Path

    from stackemic.adapters import sdk

    assert not any(
        hasattr(sdk, name)
        for name in (
            "AdapterDevtoolsCard",
            "AdapterDevtoolsField",
            "AdapterDevtoolsLink",
        )
    )
    assert {field.name for field in fields(sdk.AdapterProjection)} == {"routes"}
    for relative in (
        "packages/adapters/cli/src/projection/devtools.py",
        "packages/adapters/swagger/src/projection.py",
    ):
        assert not Path(relative).exists()
