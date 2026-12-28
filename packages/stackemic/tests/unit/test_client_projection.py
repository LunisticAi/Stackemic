"""Projection of a full strict artifact to one named client."""

from __future__ import annotations

import copy

import pytest
from stackemic.runtime.codegen.artifacts.client_generation.artifacts_contract import (
    assert_strict_artifact_v3,
)
from stackemic.runtime.codegen.artifacts.client_generation.client_projection import (
    project_client_artifact,
)


def _endpoint(endpoint_id: str, path: str, model_id: str, method: str, **extra) -> dict:
    return {
        "id": endpoint_id,
        "method": "GET",
        "path": path,
        "path_params": [],
        "query_params": [],
        "request_required": False,
        "request_schema": None,
        "response_schema": {"$ref": "#/components/schemas/Reply"},
        "response_transport": "json",
        "stream_item_schema": None,
        "options": {"stream": False},
        "related_methods": [{"model_id": model_id, "method_name": method}],
        **extra,
    }


def _stack(model: str, export: str, methods: dict[str, str], paths: dict[str, str]) -> dict:
    return {
        "export_name": export,
        "model_name": model.split(":")[1],
        "module": model.split(":")[0],
        "primary_model_id": model,
        "model_ids": [model],
        "constellation_ids": [],
        "surface_ids": [],
        "endpoint_ids": list(methods.values()),
        "methods": {
            name: {
                "endpoint_id": endpoint_id,
                "http_method": "GET",
                "path": paths[name],
                "path_params": [],
                "query_params": [],
                "has_body": False,
            }
            for name, endpoint_id in methods.items()
        },
    }


def _model(module: str, name: str, methods: list[str]) -> dict:
    return {
        "module": module,
        "name": name,
        "routes": {method: {"route": method} for method in methods},
    }


def _full() -> dict:
    return {
        "version": 3,
        "generated_at": "2026-01-01T00:00:00Z",
        "etag": "abc",
        "application": {"id": "demo", "root": "/tmp/demo"},
        "applications": {},
        "base_url": "/api",
        "models": {
            "demo:Task": _model("demo", "Task", ["list", "get"]),
            "demo:Note": _model("demo", "Note", ["list"]),
        },
        "endpoints": {
            "Task.list": _endpoint("Task.list", "/tasks", "demo:Task", "list"),
            "Task.get": _endpoint(
                "Task.get",
                "/tasks/get",
                "demo:Task",
                "get",
                response_schema={"$ref": "#/components/schemas/Card"},
            ),
            "Note.list": _endpoint("Note.list", "/notes", "demo:Note", "list"),
        },
        "stacks": {
            "demo:Task": _stack(
                "demo:Task",
                "TaskStack",
                {"list": "Task.list", "get": "Task.get"},
                {"list": "/tasks", "get": "/tasks/get"},
            ),
            "demo:Note": _stack(
                "demo:Note", "NoteStack", {"list": "Note.list"}, {"list": "/notes"}
            ),
        },
        "exports": {"TaskStack": "demo:Task", "NoteStack": "demo:Note"},
        "schemas": {
            "Reply": {"type": "object", "properties": {"id": {"type": "string"}}},
            "Card": {
                "type": "object",
                "properties": {"reply": {"$ref": "#/components/schemas/Reply"}},
            },
            "Unused": {"type": "object"},
            "Nested": {"type": "object"},
        },
        "client_surfaces": {
            "panels": {
                "version": 1,
                "panels": {
                    "admin": ["Task.list", "Note.list"],
                    "notes": ["Note.list"],
                },
            },
            "badges": {"version": 1, "badges": ["Note.list"]},
        },
        "peer_routes": {
            "r1": {"kind": "call", "endpoint_id": "Task.list"},
            "r2": {"kind": "call", "endpoint_id": "Note.list"},
        },
    }


def _select_panels(payload, endpoint_ids):
    panels = {
        name: [endpoint for endpoint in endpoints if endpoint in endpoint_ids]
        for name, endpoints in payload["panels"].items()
    }
    panels = {name: endpoints for name, endpoints in panels.items() if endpoints}
    return {**payload, "panels": panels} if panels else None


def _project(*ids: str, full: dict | None = None, overrides: dict | None = None) -> dict:
    return project_client_artifact(
        full or _full(), frozenset(ids), overrides, {"panels": _select_panels}
    )


def test_projection_keeps_selected_endpoints():
    result = _project("Task.list", "Task.get")

    assert set(result["endpoints"]) == {"Task.list", "Task.get"}
    assert result["base_url"] == "/api"


def test_projection_prunes_related_methods():
    full = _full()
    full["endpoints"]["Task.list"]["related_methods"].append(
        {"model_id": "demo:Note", "method_name": "list"}
    )

    result = _project("Task.list", full=full)

    assert result["endpoints"]["Task.list"]["related_methods"] == [
        {"model_id": "demo:Task", "method_name": "list"}
    ]


def test_projection_removes_empty_stacks_and_their_exports():
    result = _project("Task.list")

    assert set(result["stacks"]) == {"demo:Task"}
    assert result["exports"] == {"TaskStack": "demo:Task"}
    stack = result["stacks"]["demo:Task"]
    assert list(stack["methods"]) == ["list"]
    assert stack["endpoint_ids"] == ["Task.list"]


def test_projection_keeps_stack_models():
    result = _project("Task.list")

    assert set(result["models"]) == {"demo:Task"}


def test_projection_keeps_schema_ref_closure():
    result = _project("Task.get")

    assert set(result["schemas"]) == {"Card", "Reply"}


def test_projection_narrows_a_client_surface_with_its_owner_selector():
    result = _project("Task.list")

    assert result["client_surfaces"]["panels"] == {
        "version": 1,
        "panels": {"admin": ["Task.list"]},
    }


def test_projection_keeps_a_client_surface_without_a_selector_whole():
    assert _project("Task.list")["client_surfaces"]["badges"] == {
        "version": 1,
        "badges": ["Note.list"],
    }


def test_projection_drops_a_client_surface_that_its_selector_empties():
    full = _full()
    del full["client_surfaces"]["badges"]
    full["client_surfaces"]["panels"]["panels"] = {"notes": ["Note.list"]}

    assert "client_surfaces" not in _project("Task.list", full=full)


def test_projection_passes_a_copy_of_the_surface_to_its_selector():
    full = _full()
    original = copy.deepcopy(full)

    def select(payload, endpoint_ids):
        payload["panels"].clear()
        return payload

    project_client_artifact(full, frozenset({"Task.list"}), None, {"panels": select})

    assert full == original


def test_projection_filters_peer_routes():
    assert _project("Task.list")["peer_routes"] == {
        "r1": {"kind": "call", "endpoint_id": "Task.list"}
    }
    full = _full()
    full["peer_routes"] = {"r2": {"kind": "call", "endpoint_id": "Note.list"}}
    assert "peer_routes" not in _project("Task.list", full=full)


def test_projection_copies_applications():
    full = _full()
    full["applications"] = {
        "child": {
            "mode": "merge",
            "mount_path": None,
            "project_key": "demo",
            "source_project_key": "child",
        }
    }

    assert _project("Task.list", full=full)["applications"] == full["applications"]


def test_projection_result_is_strict():
    result = _project("Task.get", "Note.list")

    assert "generated_at" not in result
    assert "etag" not in result
    assert_strict_artifact_v3({**result, "generated_at": "2026-01-01T00:00:00Z"})


def test_projection_of_empty_selection_is_strict():
    result = _project()

    assert result["endpoints"] == {} and result["stacks"] == {} and result["schemas"] == {}
    assert_strict_artifact_v3({**result, "generated_at": "2026-01-01T00:00:00Z"})


def test_projection_does_not_mutate_input():
    full = _full()
    before = copy.deepcopy(full)

    _project("Task.list", full=full)

    assert full == before


def test_projection_rejects_unknown_endpoint():
    with pytest.raises(ValueError, match="Client selection names unknown endpoint 'Nope.list'."):
        _project("Nope.list")


def test_projection_renames_a_client_method():
    result = _project("Task.list", "Task.get", overrides={"Task.list": {"method_name": "all"}})

    assert list(result["stacks"]["demo:Task"]["methods"]) == ["all", "get"]
    assert set(result["models"]["demo:Task"]["routes"]) == {"all", "get"}
    assert result["endpoints"]["Task.list"]["related_methods"] == [
        {"model_id": "demo:Task", "method_name": "all"}
    ]
    assert_strict_artifact_v3({**result, "generated_at": "2026-01-01T00:00:00Z"})


def test_projection_rename_replaces_an_unselected_route_with_the_same_name():
    result = _project("Task.list", overrides={"Task.list": {"method_name": "get"}})

    assert result["models"]["demo:Task"]["routes"] == {"get": {"route": "list"}}
    assert_strict_artifact_v3({**result, "generated_at": "2026-01-01T00:00:00Z"})


def test_projection_rejects_a_method_name_used_twice():
    with pytest.raises(ValueError, match="Client method 'get' of stack 'demo:Task' is used twice."):
        _project("Task.list", "Task.get", overrides={"Task.list": {"method_name": "get"}})


def test_projection_applies_text_and_tag_overrides():
    full = _full()
    full["endpoints"]["Task.list"].update(summary="List.", description="Base.", tags=["a"])

    result = _project(
        "Task.list",
        full=full,
        overrides={
            "Task.list": {
                "summary": "All tasks.",
                "description": {"append": "More."},
                "tags": ("b", "a"),
            }
        },
    )

    endpoint = result["endpoints"]["Task.list"]
    assert endpoint["summary"] == "All tasks."
    assert endpoint["description"] == "Base.\n\nMore."
    assert endpoint["tags"] == ["a", "b"]
    assert full["endpoints"]["Task.list"]["summary"] == "List."
