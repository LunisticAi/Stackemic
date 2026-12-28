from __future__ import annotations

from typing import Any

import pytest
from stackemic.core.contracts.config import RouteSpec, TypeInfo
from stackemic.core.contracts.typing import AnnotationResolutionError
from stackemic.runtime.codegen.artifacts.client_generation.export import openapi_build
from stackemic.transport import endpoint as transport


def _route(
    handler: Any,
    *,
    method: str = "POST",
    path: str = "/items",
    parameters: dict[str, Any] | None = None,
    parameter_descriptions: dict[str, str] | None = None,
) -> RouteSpec:
    return RouteSpec(
        id=f"Item:{method}:{path}",
        owner="Item",
        path=path,
        http_method=method,
        method_name="create",
        handler=handler,
        type_info=TypeInfo(
            parameters=parameters or {},
            parameter_descriptions=parameter_descriptions or {},
        ),
    )


def test_transport_contract_reuses_compilation_without_sharing_mutable_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(self, name: str) -> None:
        return None

    route = _route(handler, parameters={"name": str})
    compile_calls = 0
    compile_schema = transport.annotation_to_schema

    def counting_compile(annotation: Any) -> dict[str, Any]:
        nonlocal compile_calls
        compile_calls += 1
        return compile_schema(annotation)

    monkeypatch.setattr(transport, "annotation_to_schema", counting_compile)

    first = transport.build_transport_contract(route)
    first.parameters[0].schema["x-mutated-by-caller"] = True
    second = transport.build_transport_contract(route)

    assert compile_calls == 1
    assert first is not second
    assert "x-mutated-by-caller" not in second.parameters[0].schema


@pytest.mark.parametrize(
    ("mutation", "expected_location", "expected_type"),
    [
        (lambda route, handler: setattr(route, "http_method", "GET"), "query", "string"),
        (lambda route, handler: setattr(route, "path", "/items/{name}"), "path", "string"),
        (
            lambda route, handler: route.type_info.parameters.__setitem__("name", int),
            "body",
            "integer",
        ),
    ],
)
def test_transport_contract_cache_invalidates_for_route_metadata_changes(
    mutation: Any,
    expected_location: str,
    expected_type: str,
) -> None:
    def handler(self, name: str) -> None:
        return None

    route = _route(handler, parameters={"name": str})
    transport.build_transport_contract(route)

    mutation(route, handler)
    updated = transport.build_transport_contract(route)

    assert updated.parameters[0].location == expected_location
    assert updated.parameters[0].schema["type"] == expected_type


def test_transport_contract_cache_invalidates_for_handler_replacement() -> None:
    def original(self, name: str) -> None:
        return None

    def replacement(self, count: int) -> None:
        return None

    route = _route(original, parameters={"name": str})
    transport.build_transport_contract(route)

    route.handler = replacement
    route.type_info.parameters = {"count": int}
    updated = transport.build_transport_contract(route)

    assert [parameter.name for parameter in updated.parameters] == ["count"]
    assert updated.parameters[0].schema["type"] == "integer"


def test_transport_contract_cache_invalidates_for_mutated_handler_defaults() -> None:
    def handler(self, count: int = 1) -> None:
        return None

    route = _route(handler, parameters={"count": int})
    initial = transport.build_transport_contract(route)
    assert initial.parameters[0].schema["default"] == 1

    handler.__defaults__ = (2,)
    updated = transport.build_transport_contract(route)

    assert updated.parameters[0].schema["default"] == 2


def test_transport_contract_does_not_reintroduce_raw_signature_annotations() -> None:
    def handler(self, name: str) -> None:
        return None

    contract = transport.build_transport_contract(_route(handler))

    assert contract.parameters[0].annotation is Any
    assert contract.parameters[0].schema == {"type": "object"}


def test_transport_contract_rejects_raw_type_info_annotations() -> None:
    def handler(self, name: str) -> None:
        return None

    route = _route(handler, parameters={"name": "str"})

    with pytest.raises(AnnotationResolutionError, match="name"):
        transport.build_transport_contract(route)


def test_transport_contract_carries_graph_parameter_descriptions_on_outer_schemas() -> None:
    def handler(self, done: bool | None = None, limit: int = 10) -> None:
        return None

    contract = transport.build_transport_contract(
        _route(
            handler,
            method="GET",
            parameters={"done": bool | None, "limit": int},
            parameter_descriptions={"done": "Filter by completion state."},
        )
    )

    parameters = {parameter.name: parameter for parameter in contract.parameters}
    done_schema = parameters["done"].schema
    assert done_schema["description"] == "Filter by completion state."
    assert any(branch == {"type": "null"} for branch in done_schema["anyOf"])
    assert "description" not in parameters["limit"].schema


def test_transport_contract_request_schema_carries_body_descriptions() -> None:
    def handler(self, title: str) -> None:
        return None

    contract = transport.build_transport_contract(
        _route(
            handler,
            parameters={"title": str},
            parameter_descriptions={"title": "Short title identifying the task."},
        )
    )

    assert (
        contract.request_schema["properties"]["title"]["description"]
        == "Short title identifying the task."
    )


def test_transport_contract_cache_invalidates_for_description_changes() -> None:
    def handler(self, done: bool) -> None:
        return None

    route = _route(
        handler,
        method="GET",
        parameters={"done": bool},
        parameter_descriptions={"done": "Original description."},
    )
    initial = transport.build_transport_contract(route)
    assert initial.parameters[0].schema["description"] == "Original description."

    route.type_info.parameter_descriptions["done"] = "Updated description."
    updated = transport.build_transport_contract(route)
    assert updated.parameters[0].schema["description"] == "Updated description."

    route.type_info.parameter_descriptions.clear()
    cleared = transport.build_transport_contract(route)
    assert "description" not in cleared.parameters[0].schema


def test_transport_contract_does_not_share_mutated_description_schemas() -> None:
    def handler(self, done: bool) -> None:
        return None

    route = _route(
        handler,
        method="GET",
        parameters={"done": bool},
        parameter_descriptions={"done": "Filter by completion state."},
    )

    first = transport.build_transport_contract(route)
    first.parameters[0].schema["description"] = "Mutated by caller."
    second = transport.build_transport_contract(route)

    assert second.parameters[0].schema["description"] == "Filter by completion state."


def test_openapi_renders_parameter_descriptions_on_parameter_objects() -> None:
    def handler(self, done: bool) -> None:
        return None

    route = _route(
        handler,
        method="GET",
        parameters={"done": bool},
        parameter_descriptions={"done": "Filter by completion state."},
    )
    registry = openapi_build._ModelSchemaRegistry(components={}, class_refs={}, route_refs={})

    rendered = openapi_build._render_route_operation(route, registry)

    assert rendered is not None
    _path, _method, operation = rendered
    parameter = operation["parameters"][0]
    assert parameter["description"] == "Filter by completion state."
    assert "description" not in parameter["schema"]
