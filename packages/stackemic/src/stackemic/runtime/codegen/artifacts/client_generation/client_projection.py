"""Project a full strict artifact to the endpoints that one named client selects."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from stackemic.adapters.sdk.endpoint_metadata import apply_text_value
from stackemic.plugins.sdk.client_surfaces import ClientSurfaceSelect

from .artifacts_contract import GENERATION_METADATA_KEYS


def project_client_artifact(
    full: Mapping[str, Any],
    endpoint_ids: frozenset[str],
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
    surface_selectors: Mapping[str, ClientSurfaceSelect] | None = None,
) -> dict[str, Any]:
    """Return the strict artifact of one client.

    ``overrides`` maps a selected endpoint ID to its client fields:
    ``method_name`` renames the stack method, ``summary`` and ``description``
    apply the shared text rule to the endpoint text, and ``tags`` append.
    ``surface_selectors`` maps a client surface name to the ``select`` function of
    its owner. A surface without a selector is kept whole.
    The input is never mutated. The result carries no generation metadata
    (``generated_at``, ``etag``); the writer sets both.
    """
    payload: dict[str, Any] = json.loads(json.dumps(full))
    endpoints: dict[str, Any] = payload["endpoints"]
    for endpoint_id in sorted(endpoint_ids):
        if endpoint_id not in endpoints:
            raise ValueError(f"Client selection names unknown endpoint {endpoint_id!r}.")
    kept_endpoints = {key: value for key, value in endpoints.items() if key in endpoint_ids}

    stacks: dict[str, Any] = {}
    for stack_id, stack in payload["stacks"].items():
        methods = {
            name: method
            for name, method in stack["methods"].items()
            if method.get("endpoint_id") in endpoint_ids
        }
        if not methods:
            continue
        stack["methods"] = methods
        stack["endpoint_ids"] = [key for key in stack["endpoint_ids"] if key in endpoint_ids]
        stacks[stack_id] = stack

    for endpoint in kept_endpoints.values():
        endpoint["related_methods"] = [
            related for related in endpoint["related_methods"] if related.get("model_id") in stacks
        ]
    _apply_overrides(payload, kept_endpoints, stacks, overrides or {})

    model_ids: set[str] = set(stacks)
    for stack in stacks.values():
        model_ids.add(stack["primary_model_id"])
        model_ids.update(stack["model_ids"])
    for endpoint in kept_endpoints.values():
        model_ids.update(related["model_id"] for related in endpoint["related_methods"])
    models = {key: value for key, value in payload["models"].items() if key in model_ids}

    schema_names = _schema_closure((kept_endpoints, models), payload["schemas"])

    payload["endpoints"] = kept_endpoints
    payload["stacks"] = stacks
    payload["exports"] = {
        name: stack_id for name, stack_id in payload["exports"].items() if stack_id in stacks
    }
    payload["models"] = models
    payload["schemas"] = {
        key: value for key, value in payload["schemas"].items() if key in schema_names
    }
    _project_client_surfaces(payload, endpoint_ids, surface_selectors or {})
    if "peer_routes" in payload:
        peer_routes = {
            route_id: entry
            for route_id, entry in payload["peer_routes"].items()
            if entry.get("endpoint_id") in endpoint_ids
        }
        if peer_routes:
            payload["peer_routes"] = peer_routes
        else:
            del payload["peer_routes"]
    for key in GENERATION_METADATA_KEYS:
        payload.pop(key, None)
    return payload


def _apply_overrides(
    payload: dict[str, Any],
    endpoints: dict[str, Any],
    stacks: dict[str, Any],
    overrides: Mapping[str, Mapping[str, Any]],
) -> None:
    for endpoint_id, fields in overrides.items():
        endpoint = endpoints[endpoint_id]
        for key in ("summary", "description"):
            if key in fields:
                text = apply_text_value(fields[key], endpoint.get(key) or "")
                if text is None:
                    raise ValueError(f"Client endpoint {endpoint_id!r} has an invalid {key}.")
                endpoint[key] = text
        if "tags" in fields:
            endpoint["tags"] = list(dict.fromkeys([*endpoint.get("tags", []), *fields["tags"]]))
    renames = {
        endpoint_id: fields["method_name"]
        for endpoint_id, fields in overrides.items()
        if "method_name" in fields
    }
    if not renames:
        return
    for stack_id, stack in stacks.items():
        methods: dict[str, Any] = {}
        renamed: dict[str, str] = {}
        for old_name, method in stack["methods"].items():
            new_name = renames.get(method["endpoint_id"], old_name)
            if new_name in methods:
                raise ValueError(f"Client method {new_name!r} of stack {stack_id!r} is used twice.")
            methods[new_name] = method
            if new_name != old_name:
                renamed[old_name] = new_name
        if not renamed:
            continue
        stack["methods"] = methods
        model = payload["models"].get(stack_id)
        routes = model.get("routes") if isinstance(model, dict) else None
        if isinstance(routes, dict):
            new_names = set(renamed.values())
            # A route that keeps a name that a renamed method now takes belongs to
            # a method this client does not select, so the client drops it.
            model["routes"] = {
                renamed.get(name, name): route
                for name, route in routes.items()
                if name in renamed or name not in new_names
            }
        for endpoint in endpoints.values():
            for related in endpoint["related_methods"]:
                if related.get("model_id") == stack_id and related.get("method_name") in renamed:
                    related["method_name"] = renamed[related["method_name"]]


def _project_client_surfaces(
    payload: dict[str, Any],
    endpoint_ids: frozenset[str],
    selectors: Mapping[str, ClientSurfaceSelect],
) -> None:
    surfaces = payload.get("client_surfaces")
    if not isinstance(surfaces, dict):
        return
    for name in list(surfaces):
        select = selectors.get(name)
        if select is None:
            continue
        selected = select(surfaces[name], endpoint_ids)
        if selected is None:
            del surfaces[name]
        else:
            surfaces[name] = json.loads(json.dumps(selected))
    if not surfaces:
        del payload["client_surfaces"]


def _schema_closure(roots: Iterable[Any], schemas: Mapping[str, Any]) -> set[str]:
    """Names of the schemas that the roots reach through ``$ref`` values."""
    found: set[str] = set()
    pending: list[Any] = list(roots)
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref" and isinstance(value, str):
                    name = value.rsplit("/", 1)[-1]
                    if name in schemas and name not in found:
                        found.add(name)
                        pending.append(schemas[name])
                else:
                    pending.append(value)
        elif isinstance(node, list):
            pending.extend(node)
    return found


__all__ = ["project_client_artifact"]
