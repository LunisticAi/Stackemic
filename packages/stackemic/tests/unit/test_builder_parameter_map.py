from __future__ import annotations

from types import SimpleNamespace

from stackemic.core.contracts.config import RouteSpec
from stackemic.runtime.serve.execution.payload import merge_request_inputs, normalize_payload


def _route_spec() -> RouteSpec:
    return RouteSpec(
        id="",
        owner="Item",
        path="/items/{id}",
        http_method="POST",
        method_name="create",
    )


def test_merge_request_inputs_combines_path_query_and_body() -> None:
    spec = _route_spec()
    spec.type_info = SimpleNamespace(parameters={"id": int, "name": str})
    merged = merge_request_inputs({"name": "x"}, {}, {"id": "42"}, spec)
    assert merged == {"name": "x", "id": "42"}


def test_normalize_payload_coerces_known_fields() -> None:
    spec = _route_spec()
    spec.type_info = SimpleNamespace(parameters={"id": int, "name": str})
    payload = normalize_payload({"id": "42", "name": "alpha"}, set(), spec, None)
    assert payload["id"] == 42
    assert payload["name"] == "alpha"
