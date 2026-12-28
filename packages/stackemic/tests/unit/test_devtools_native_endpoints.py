from __future__ import annotations

import copy

import pytest
from stackemic.runtime.devtools.topology.endpoints import compile_endpoint_registry


def socket_route() -> dict:
    return {
        "method": "WEBSOCKET",
        "path": "/live",
        "stack_id": "app:Events",
        "model_id": "app:Events",
        "method_name": "live",
        "summary": None,
        "description": None,
        "tags": [],
        "options": {},
    }


def test_native_registry_keeps_http_artifacts_unchanged():
    strict = {
        "Events_read": {"id": "Events_read", "method": "GET", "path": "/events"},
        "Events_live": {"id": "Events_live", "method": "WEBSOCKET", "path": "/live"},
    }
    original = copy.deepcopy(strict)
    native = {"http": {"method": "GET", "path": "/events"}, "socket": socket_route()}
    endpoints = compile_endpoint_registry(
        strict, native, {"http": "Events_read", "socket": "Events_live"}
    )
    assert strict == original
    assert endpoints["Events_read"] == strict["Events_read"]
    assert endpoints["Events_live"] == {**socket_route(), "id": "Events_live"}


@pytest.mark.parametrize(
    "native,identities",
    [
        ({}, {"socket": "Events_live"}),
        ({"socket": socket_route()}, {}),
    ],
)
def test_native_registry_rejects_unmatched_routes(native, identities):
    with pytest.raises(ValueError, match="Native routes must match"):
        compile_endpoint_registry({}, native, identities)


def test_native_registry_does_not_hide_missing_http_artifacts():
    with pytest.raises(ValueError, match="Native HTTP routes must map"):
        compile_endpoint_registry(
            {}, {"http": {"method": "GET", "path": "/events"}}, {"http": "Events_read"}
        )


def test_native_registry_rejects_http_websocket_identity_collision():
    with pytest.raises(ValueError, match="WebSocket routes must not map"):
        compile_endpoint_registry(
            {"Events_live": {}}, {"socket": socket_route()}, {"socket": "Events_live"}
        )


def test_native_registry_rejects_conflicting_socket_routes():
    with pytest.raises(ValueError, match="Conflicting native WebSocket"):
        compile_endpoint_registry(
            {"Events_live": {"id": "Events_live", "method": "WEBSOCKET", "path": "/live"}},
            {
                "one": socket_route(),
                "two": {**socket_route(), "path": "/other"},
            },
            {"one": "Events_live", "two": "Events_live"},
        )


@pytest.mark.parametrize("field", ["method", "path", "stack_id", "model_id", "method_name"])
def test_native_registry_rejects_missing_metadata(field):
    route = socket_route()
    del route[field]
    with pytest.raises(
        ValueError, match=field if field not in {"method", "path"} else f"a {field}"
    ):
        compile_endpoint_registry({}, {"socket": route}, {"socket": "Events_live"})


@pytest.mark.parametrize("endpoint_id", ["", None, 1])
def test_native_registry_rejects_invalid_endpoint_identities(endpoint_id):
    with pytest.raises(ValueError, match="non-empty endpoint identities"):
        compile_endpoint_registry({}, {"socket": socket_route()}, {"socket": endpoint_id})


def test_native_registry_requires_generated_websocket_contract():
    with pytest.raises(ValueError, match="Native WebSocket routes must map"):
        compile_endpoint_registry({}, {"socket": socket_route()}, {"socket": "Events_live"})


def test_websocket_snippet_uses_schema_typed_inputs():
    from stackemic.runtime.devtools.devtools_view_rendering import render_endpoint_snippets

    endpoint = {
        "id": "Events_live",
        "method": "WEBSOCKET",
        "path_params": ["room"],
        "required_query_params": ["revision", "kinds"],
        "path_param_schemas": {"room": {"type": "string"}},
        "query_param_schemas": {
            "revision": {"type": "integer", "minimum": 1},
            "kinds": {"type": "array", "items": {"enum": ["updated"]}},
        },
    }
    stacks = {
        "Events": {
            "export_name": "EventsStack",
            "methods": {"live": {"endpoint_id": "Events_live"}},
        }
    }
    snippet = render_endpoint_snippets(endpoint, stacks, {})["javascript"]
    assert 'room: "value"' in snippet
    assert "revision: 1" in snippet
    assert 'kinds: ["updated"]' in snippet
