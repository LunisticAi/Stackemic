from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

import pytest
from stackemic import DELETE, GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.runtime.devtools.devtools_view import compile_devtools_view
from stackemic.runtime.internal import devtools as runtime_tools_devtools
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


def _stackemic_with_runtime_tools(
    *,
    stacks,
    runtime_tools: str | dict[str, dict[str, object]] | None = "dev",
    plugins=None,
    adapters=None,
) -> Stackemic:
    return Stackemic(
        "app",
        stacks=stacks,
        database=testing_database_for(stacks),
        project_root=Path(__file__).resolve().parents[4],
        mode="dev",
        runtime_tools=runtime_tools,
        plugins=plugins,
        adapters=adapters,
    )


def _write_artifacts(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_devtools_view_cache(
    project_key: str,
    payload: dict,
    topology: dict,
    *,
    app_graph: dict | None = None,
) -> None:
    from stackemic.runtime.codegen.catalog.cache import cache_project_json_by_key

    graph = compile_devtools_view(payload, topology)
    graph["app_graph"] = app_graph if isinstance(app_graph, dict) else {}
    cache_project_json_by_key(project_key, "devtools_view", graph)


def _runtime_topology_for_strict_payload(payload: dict, *, app: Stackemic | None = None) -> dict:
    from stackemic.adapters.sdk.documentation import adapter_documentation_id
    from stackemic.runtime.devtools.topology.identity import route_endpoint_id

    endpoint_ids = sorted((payload.get("endpoints") or {}).keys())
    stack_ids = sorted((payload.get("stacks") or {}).keys())
    if app is None:
        route_endpoint_ids = {endpoint_id: endpoint_id for endpoint_id in endpoint_ids}
        output_specs = [("starlette", "starlette", "asgi", True, {})]
    else:
        actual_routes = {
            str(route.id): route_endpoint_id(route)
            for route in app.config.iter_routes()
            if getattr(route, "id", None)
        }
        matching_routes = {
            route_id: endpoint_id
            for route_id, endpoint_id in actual_routes.items()
            if endpoint_id in endpoint_ids
        }
        route_endpoint_ids = (
            matching_routes
            if set(matching_routes.values()) == set(endpoint_ids)
            else {endpoint_id: endpoint_id for endpoint_id in endpoint_ids}
        )
        output_specs = [
            (
                output_name,
                output.adapter_name,
                output.kind,
                output.is_primary,
                dict(output.metadata),
            )
            for output_name, output in sorted(app.outputs.items())
        ]
    route_id_by_endpoint = {
        endpoint_id: route_id for route_id, endpoint_id in route_endpoint_ids.items()
    }

    adapter_documents = {}
    adapter_records = {}
    endpoint_exposure = {endpoint_id: {} for endpoint_id in endpoint_ids}
    endpoint_adapter_entities = {endpoint_id: {} for endpoint_id in endpoint_ids}
    for output_name, adapter_name, output_kind, is_primary, metadata in output_specs:
        is_mcp = adapter_name == "fastmcp"
        surface_name = "default"
        surface_id = adapter_documentation_id(output_name, surface_name)
        entities = []
        exposures_by_endpoint = {}
        for endpoint_id in endpoint_ids:
            raw_endpoint = payload["endpoints"][endpoint_id]
            route_id = route_id_by_endpoint[endpoint_id]
            method = str(raw_endpoint.get("method") or "GET").upper()
            path = str(raw_endpoint.get("path") or "")
            if is_mcp:
                entity_kind = "mcp.tool"
                identity = endpoint_id.replace(".", "_")
                native_contract = {
                    "name": identity,
                    "inputSchema": raw_endpoint.get("request_schema") or {"type": "object"},
                }
                exposure_kind = "tool"
                transport = "mcp"
            else:
                entity_kind = "http.operation"
                identity = f"{method} {path}"
                native_contract = {
                    "method": method,
                    "path": path,
                    "operation": {
                        "operationId": endpoint_id,
                        "responses": {"200": {"description": "Success"}},
                    },
                    "components": {},
                }
                exposure_kind = "route"
                transport = "http"
            entity_id = adapter_documentation_id(output_name, surface_name, entity_kind, identity)
            entity = {
                "id": entity_id,
                "surface_id": surface_id,
                "route_id": route_id,
                "kind": entity_kind,
                "origin": "endpoint",
                "name": identity,
                "title": str(raw_endpoint.get("summary") or identity),
                "description": str(raw_endpoint.get("description") or ""),
                "enabled": True,
                "requirements": [],
                "input_schema": native_contract.get("inputSchema"),
                "output_schema": None,
                "schema_source": "native" if is_mcp else "core",
                "native_contract": native_contract,
                "examples": [],
            }
            entities.append(entity)
            exposure = {
                "route_id": route_id,
                "output_name": output_name,
                "adapter_name": adapter_name,
                "surface_name": surface_name,
                "transport": transport,
                "visible": True,
                "kind": exposure_kind,
                "name": identity,
                "tags": list(raw_endpoint.get("tags") or []),
                "description": entity["description"],
                "metadata": {"documentation_entity_id": entity_id},
            }
            exposures_by_endpoint.setdefault(endpoint_id, []).append(exposure)
            endpoint_adapter_entities[endpoint_id].setdefault(output_name, []).append(entity_id)
        surface = {
            "id": surface_id,
            "name": surface_name,
            "interface": "MCP" if is_mcp else "ASGI",
            "description": f"{adapter_name} test surface.",
            "status": "configured",
            "transports": [],
            "requirements": [],
            "entity_ids": [entity["id"] for entity in entities],
        }
        adapter_documents[output_name] = {
            "version": 1,
            "output_name": output_name,
            "adapter_name": adapter_name,
            "title": adapter_name,
            "description": f"{adapter_name} integration fixture.",
            "status": "configured",
            "catalog_scope": "managed",
            "packages": [],
            "requirements": [],
            "surfaces": [surface],
            "entities": entities,
        }
        all_exposures = [
            item for endpoint_items in exposures_by_endpoint.values() for item in endpoint_items
        ]
        adapter_records[output_name] = {
            "output_name": output_name,
            "adapter_name": adapter_name,
            "kind": output_kind,
            "is_primary": is_primary,
            "route_count": len(endpoint_ids),
            "visible_route_count": len(endpoint_ids),
            "exposure_count": len(all_exposures),
            "entity_count": len(entities),
            "visible_entity_count": len(entities),
            "transports": ["mcp" if is_mcp else "http"],
            "metadata": metadata,
        }
        for endpoint_id, items in exposures_by_endpoint.items():
            endpoint_exposure[endpoint_id][output_name] = sorted(
                items,
                key=lambda item: (
                    item["surface_name"],
                    item["route_id"],
                    item["transport"],
                    item["metadata"]["documentation_entity_id"],
                ),
            )

    return {
        "version": 2,
        "generated_at": payload.get("generated_at", ""),
        "app_name": getattr(app, "name", "app"),
        "project_key": getattr(app, "project_key", "app"),
        "primary_adapter_output": getattr(app, "primary_adapter_name", "starlette"),
        "adapters": adapter_records,
        "adapter_documents": adapter_documents,
        "plugins": {},
        "stacks": {
            stack_id: {
                "id": stack_id,
                "stack_name": stack_id.split(":")[-1],
                "stack_scope_id": None,
                "application_id": None,
                "plugin_application_ids": [],
            }
            for stack_id in stack_ids
        },
        "endpoint_exposure": endpoint_exposure,
        "endpoint_adapter_entities": endpoint_adapter_entities,
        "route_endpoint_ids": dict(sorted(route_endpoint_ids.items())),
        "native_routes": {
            route_id: {
                "method": payload["endpoints"][endpoint_id]["method"],
                "path": payload["endpoints"][endpoint_id]["path"],
            }
            for route_id, endpoint_id in route_endpoint_ids.items()
        },
    }


def _strict_payload() -> dict:
    payload = {
        "version": 3,
        "generated_at": "2026-03-04T00:00:00Z",
        "base_url": "/api",
        "endpoints": {
            "Conversation.create": {
                "id": "Conversation.create",
                "method": "POST",
                "path": "/api/conversations",
                "summary": "Create conversation",
                "description": None,
                "tags": ["conversation"],
                "path_params": [],
                "query_params": ["project_id"],
                "path_param_schemas": {},
                "query_param_schemas": {
                    "project_id": {"type": "string"},
                },
                "request_required": True,
                "request_schema": {"$ref": "#/components/schemas/CreateConversationRequest"},
                "response_schema": {"$ref": "#/components/schemas/Conversation"},
                "success_status": "201",
                "options": {
                    "cache_ttl": 5,
                    "rate_limit": "10/min",
                },
                "error_contract": {},
                "related_methods": [
                    {
                        "model_id": "demo:Conversation",
                        "model_name": "Conversation",
                        "export_name": "Conversation",
                        "method_name": "create",
                        "init_schema": None,
                        "result_schema": None,
                    }
                ],
            },
            "Conversation.delete": {
                "id": "Conversation.delete",
                "method": "DELETE",
                "path": "/api/conversations/{conversation_id}",
                "summary": "Delete conversation",
                "description": None,
                "tags": ["conversation"],
                "path_params": ["conversation_id"],
                "query_params": [],
                "path_param_schemas": {},
                "query_param_schemas": {},
                "request_required": False,
                "request_schema": None,
                "response_schema": {"type": "object", "properties": {}},
                "success_status": "204",
                "options": {},
                "error_contract": {},
                "related_methods": [
                    {
                        "model_id": "demo:Conversation",
                        "model_name": "Conversation",
                        "export_name": "Conversation",
                        "method_name": "delete",
                        "init_schema": None,
                        "result_schema": None,
                    }
                ],
            },
            "Conversation.bulk_add": {
                "id": "Conversation.bulk_add",
                "method": "POST",
                "path": "/api/conversations/blocks/bulk_add",
                "summary": "Bulk add blocks",
                "description": None,
                "tags": ["conversation"],
                "path_params": [],
                "query_params": [],
                "path_param_schemas": {},
                "query_param_schemas": {},
                "request_required": True,
                "request_schema": {
                    "type": "object",
                    "properties": {
                        "message_run_id": {"type": "string"},
                        "block_type": {"type": "string"},
                        "block_owner": {"type": "string"},
                        "sequence_order": {"type": "integer"},
                        "content": {"type": "string"},
                        "tool_call_id": {"type": "string"},
                    },
                    "required": ["message_run_id", "block_type", "block_owner", "sequence_order"],
                },
                "response_schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}},
                "success_status": "200",
                "options": {},
                "error_contract": {},
                "related_methods": [
                    {
                        "model_id": "demo:Conversation",
                        "model_name": "Conversation",
                        "export_name": "Conversation",
                        "method_name": "bulk_add",
                        "init_schema": None,
                        "result_schema": None,
                    }
                ],
            },
        },
        "stacks": {
            "demo:Conversation": {
                "export_name": "Conversation",
                "model_name": "Conversation",
                "module": "demo",
                "summary": "Conversation flow operations.",
                "description": "Core create/delete/bulk-add endpoints for conversations.",
                "kind": "stack",
                "primary_model_id": "demo:Conversation",
                "model_ids": ["demo:Conversation"],
                "constellation_ids": ["demo:ConversationArchive"],
                "surface_ids": ["demo:ConversationSurface"],
                "endpoint_ids": [
                    "Conversation.create",
                    "Conversation.delete",
                    "Conversation.bulk_add",
                ],
                "methods": {
                    "create": {
                        "endpoint_id": "Conversation.create",
                        "path": "/api/conversations",
                        "http_method": "POST",
                        "path_params": [],
                        "query_params": ["project_id"],
                        "path_param_schemas": {},
                        "query_param_schemas": {
                            "project_id": {"type": "string"},
                        },
                        "has_body": True,
                        "request_schema": {
                            "$ref": "#/components/schemas/CreateConversationRequest"
                        },
                    },
                    "delete": {
                        "endpoint_id": "Conversation.delete",
                        "path": "/api/conversations/{conversation_id}",
                        "http_method": "DELETE",
                        "path_params": ["conversation_id"],
                        "query_params": [],
                        "path_param_schemas": {},
                        "query_param_schemas": {},
                        "has_body": False,
                        "request_schema": None,
                    },
                    "add": {
                        "endpoint_id": "Conversation.add",
                        "path": "/api/conversations/blocks/add",
                        "http_method": "POST",
                        "path_params": [],
                        "query_params": [],
                        "path_param_schemas": {},
                        "query_param_schemas": {},
                        "has_body": True,
                        "request_schema": {
                            "type": "object",
                            "properties": {
                                "message_run_id": {"type": "string"},
                                "block_type": {"type": "string"},
                                "block_owner": {"type": "string"},
                                "sequence_order": {"type": "integer"},
                                "content": {"type": "string"},
                                "tool_call_id": {"type": "string"},
                            },
                            "required": [
                                "message_run_id",
                                "block_type",
                                "block_owner",
                                "sequence_order",
                            ],
                        },
                    },
                    "bulk_add": {
                        "endpoint_id": "Conversation.bulk_add",
                        "path": "/api/conversations/blocks/bulk_add",
                        "http_method": "POST",
                        "path_params": [],
                        "query_params": [],
                        "path_param_schemas": {},
                        "query_param_schemas": {},
                        "has_body": True,
                        "request_schema": {
                            "type": "object",
                            "properties": {
                                "message_run_id": {"type": "string"},
                                "block_type": {"type": "string"},
                                "block_owner": {"type": "string"},
                                "sequence_order": {"type": "integer"},
                                "content": {"type": "string"},
                                "tool_call_id": {"type": "string"},
                            },
                            "required": [
                                "message_run_id",
                                "block_type",
                                "block_owner",
                                "sequence_order",
                            ],
                        },
                    },
                },
            }
        },
        "exports": {"Conversation": "demo:Conversation"},
        "models": {
            "demo:Conversation": {
                "name": "Conversation",
                "module": "demo",
                "summary": "Conversation model.",
                "description": "Conversational state and lifecycle data.",
                "table_name": "conversations",
                "kind": "model",
                "constellation_name": "conversation_archive",
                "routes": {
                    "create": {
                        "http_method": "POST",
                        "route": "create",
                        "path": "/api/conversations",
                        "openapi_path": "/api/conversations",
                        "doc": {
                            "summary": "Create conversation",
                            "description": "",
                        },
                        "summary": "Create conversation",
                        "is_async": False,
                        "stream": False,
                        "permissions": [],
                        "rate_limit": "10/min",
                        "operation_id": "Conversation.create",
                        "path_params": [],
                        "query_params": ["project_id"],
                        "has_body": True,
                        "request_required": True,
                        "success_status": "201",
                    },
                    "delete": {
                        "http_method": "DELETE",
                        "route": "{conversation_id}",
                        "path": "/api/conversations/{conversation_id}",
                        "openapi_path": "/api/conversations/{conversation_id}",
                        "doc": {
                            "summary": "Delete conversation",
                            "description": "",
                        },
                        "summary": "Delete conversation",
                        "is_async": False,
                        "stream": False,
                        "permissions": [],
                        "rate_limit": None,
                        "operation_id": "Conversation.delete",
                        "path_params": ["conversation_id"],
                        "query_params": [],
                        "has_body": False,
                        "request_required": False,
                        "success_status": "204",
                    },
                },
                "schemas": {
                    "input": {
                        "CreateConversationRequest": {
                            "schema": "CreateConversationRequest",
                            "schema_type": "body",
                        }
                    },
                    "output": {
                        "Conversation": {
                            "schema": "Conversation",
                            "schema_type": "response",
                        }
                    },
                },
            }
        },
        "schemas": {
            "CreateConversationRequest": {
                "type": "object",
                "properties": {
                    "user_prompt": {"type": "string"},
                    "score": {"type": "number"},
                    "retries": {"type": "integer"},
                    "notify": {"type": "boolean"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "metadata": {"type": "object", "additionalProperties": {"type": "string"}},
                },
                "required": ["user_prompt"],
            },
            "Conversation": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "status": {"type": "string"},
                },
                "required": ["id"],
            },
        },
    }
    return payload


def _strict_payload_with_duplicate_visible_snippet_sources() -> dict:
    payload = copy.deepcopy(_strict_payload())

    create_endpoint = payload["endpoints"]["Conversation.create"]
    create_endpoint["related_methods"] = [
        {
            "model_id": "demo:Conversation",
            "model_name": "Conversation",
            "export_name": "Conversation",
            "method_name": "create",
            "init_schema": None,
            "result_schema": None,
        },
        {
            "model_id": "demo:MessageRun",
            "model_name": "Conversation",
            "export_name": "ConversationStack",
            "method_name": "create",
            "init_schema": None,
            "result_schema": None,
        },
    ]
    payload["stacks"]["demo:MessageRun"] = {
        "export_name": "ConversationStack",
        "model_name": "Conversation",
        "module": "demo",
        "summary": "Conversation alias.",
        "description": "Primary model alias that renders the same visible snippet.",
        "methods": {
            "create": {
                "endpoint_id": "Conversation.create",
                "path": "/api/conversations",
                "http_method": "POST",
                "path_params": [],
                "query_params": ["project_id"],
                "path_param_schemas": {},
                "query_param_schemas": {
                    "project_id": {"type": "string"},
                },
                "has_body": True,
                "request_schema": {"$ref": "#/components/schemas/CreateConversationRequest"},
            }
        },
    }
    payload["models"]["demo:MessageRun"] = {
        "name": "Conversation",
        "module": "demo",
        "summary": "Conversation alias model.",
        "description": "Alias model used to reproduce duplicate snippet sources.",
        "table_name": "message_runs",
        "kind": "model",
    }
    return payload


class Conversation(Stack(BaseModel)):
    __tablename__ = "conversations"

    @POST("create")
    def create(self):
        return {"id": "1", "status": "created"}

    @POST("{conversation_id}")
    def delete(self, conversation_id: str):
        return {"id": conversation_id}


class RunMetadataDetails(TypedDict):
    source: str
    request_id: str


class RunMetadataEnvelope(TypedDict):
    audit: RunMetadataDetails
    labels: dict[str, list[str]]


@dataclass
class RetryPolicy:
    max_attempts: int
    strategy: str


class DevtoolsNestedTypedRequest(BaseModel):
    __tablename__ = "devtools_nested_typed_request"
    __route__ = "devtools_nested_typed_request"
    id: int

    @POST("create")
    def create(self, payload: RunMetadataEnvelope, policy: RetryPolicy):
        return {"ok": True}


class DevtoolsNestedTypedResponse(BaseModel):
    __tablename__ = "devtools_nested_typed_response"
    __route__ = "devtools_nested_typed_response"
    id: int

    @POST("report")
    def report(self) -> RunMetadataEnvelope:
        return {
            "audit": {"source": "svc", "request_id": "abc"},
            "labels": {"tag": ["value"]},
        }


class RuntimeDevtoolsReadOnly(BaseModel):
    __tablename__ = "runtime_tools_readonly"
    __route__ = "runtime_tools_readonly"

    id: int
    name: str

    @GET("by-name/{name}")
    def by_name(self, name: str):
        return Session.query(RuntimeDevtoolsReadOnly).filter_by(name=name).all()


class RuntimeDevtoolsMutating(BaseModel):
    __tablename__ = "runtime_tools_mutating"
    __route__ = "runtime_tools_mutating"

    id: int
    name: str

    @POST("")
    def create(self, name):
        row = RuntimeDevtoolsMutating(name=name)
        Session.add(row)
        Session.flush()
        Session.commit()
        return {"id": getattr(row, "id", None)}


class RuntimeDevtoolsNoSession(Stack(BaseModel)):
    __tablename__ = "runtime_tools_no_session"
    __route__ = "runtime_tools_no_session"

    @GET("")
    def list(self):
        return {"ok": True}


class RuntimeDevtoolsImplicitCommit(BaseModel):
    __tablename__ = "runtime_tools_implicit_commit"
    __route__ = "runtime_tools_implicit_commit"

    id: int
    name: str

    @DELETE("{item_id}")
    def remove(self, item_id: int):
        row = Session.get(RuntimeDevtoolsImplicitCommit, item_id)
        if row is not None:
            Session.delete(row)
        return {"ok": True}


def test_devtools_view_endpoint_returns_display_payload_stack_first(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "1")
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Conversation])

    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key),
        payload,
        topology,
        app_graph=app.config.to_dict(),
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view")

    assert response.status_code == 200
    compiled = response.json()

    assert compiled["version"] == 5
    assert compiled["source_artifacts_version"] == 3
    assert isinstance(compiled["models"], dict)
    assert isinstance(compiled["stacks"], dict)
    assert "demo:Conversation" in compiled["models"]
    assert "demo:Conversation" in compiled["stacks"]
    assert compiled["stacks"]["demo:Conversation"]["primary_model_id"] == "demo:Conversation"
    assert compiled["stacks"]["demo:Conversation"]["kind"] == "stack"
    assert compiled["stacks"]["demo:Conversation"]["constellation_ids"] == [
        "demo:ConversationArchive"
    ]
    assert compiled["stacks"]["demo:Conversation"]["surface_ids"] == ["demo:ConversationSurface"]
    assert "Conversation.create" in compiled["stacks"]["demo:Conversation"]["endpoint_ids"]
    assert compiled["models"]["demo:Conversation"]["constellation_name"] == "conversation_archive"
    assert "create" in compiled["models"]["demo:Conversation"]["routes"]
    assert compiled["models"]["demo:Conversation"]["schemas"]["input"][
        "CreateConversationRequest"
    ] == {
        "schema": "CreateConversationRequest",
        "schema_type": "body",
    }

    create_endpoint = compiled["endpoints"].get("Conversation.create")
    if not isinstance(create_endpoint, dict):
        create_endpoint = next(
            endpoint
            for endpoint in compiled["endpoints"].values()
            if isinstance(endpoint, dict)
            and isinstance(endpoint.get("id"), str)
            and endpoint["id"].replace("_", ".").endswith(".create")
        )
    create_snippet = create_endpoint["snippets"]
    assert "await Conversation.create" in create_snippet["javascript"]
    assert "Conversation.delete" not in create_snippet["javascript"]
    assert "Conversation.bulk_add(" not in create_snippet["javascript"]
    assert "Conversation.create(" in create_snippet["javascript"]
    assert "string" in create_snippet["javascript"]
    assert "number /* int */" in create_snippet["javascript"]
    assert "number /* float */" in create_snippet["javascript"]
    assert "boolean" in create_snippet["javascript"]
    assert "Array<string>" in create_snippet["javascript"]
    assert "Record<string, string>" in create_snippet["javascript"]
    assert ": float" not in create_snippet["javascript"]
    assert ": int" not in create_snippet["javascript"]
    assert "example" not in create_snippet["javascript"]
    assert "stackemic.client.request" not in create_snippet["javascript"]

    python_snippet = create_endpoint["snippets"]["python"]
    assert "Conversation.create(" in python_snippet
    assert "float" in python_snippet

    assert "user_prompt=str" in python_snippet
    assert "score=float" in python_snippet
    assert "retries=int" in python_snippet
    assert "notify=bool" in python_snippet
    assert "labels=list[str]" in python_snippet
    assert "metadata=dict[str, str]" in python_snippet
    assert "=string" not in python_snippet
    assert "Parameters" not in python_snippet
    assert "requests.request(" not in python_snippet

    delete_endpoint = compiled["endpoints"].get("Conversation.delete")
    if not isinstance(delete_endpoint, dict):
        delete_endpoint = next(
            endpoint
            for endpoint in compiled["endpoints"].values()
            if isinstance(endpoint, dict)
            and isinstance(endpoint.get("id"), str)
            and endpoint["id"].replace("_", ".").endswith(".delete")
        )
    delete_js_snippet = delete_endpoint["snippets"]["javascript"]
    delete_python_snippet = delete_endpoint["snippets"]["python"]
    delete_request_schema = delete_endpoint["request_schema_resolved"]
    assert isinstance(delete_request_schema, dict)
    assert delete_request_schema.get("type") == "object"
    assert delete_request_schema.get("properties", {}).get("conversation_id") == {"type": "string"}
    assert delete_request_schema.get("required") == ["conversation_id"]
    assert "await Conversation.delete({ conversation_id: string });" in delete_js_snippet
    assert "unknown" not in delete_js_snippet
    assert "Conversation.delete(conversation_id=str)" in delete_python_snippet
    assert "=Any" not in delete_python_snippet

    bulk_add_endpoint = compiled["endpoints"]["Conversation.bulk_add"]
    bulk_add_js_snippet = bulk_add_endpoint["snippets"]["javascript"]
    bulk_add_python_snippet = bulk_add_endpoint["snippets"]["python"]

    assert "await Conversation.bulk_add({ message_run_id: string" in bulk_add_js_snippet
    assert "sequence_order: number /* int */" in bulk_add_js_snippet
    assert "Conversation.bulk_add(message_run_id=str" in bulk_add_python_snippet
    assert "sequence_order=int" in bulk_add_python_snippet
    for endpoint in (create_endpoint, delete_endpoint, bulk_add_endpoint):
        assert "database_operations" not in endpoint
        assert "route_variant" not in endpoint
        assert "inactive_reason_codes" not in endpoint
        assert "inactive_reason_details" not in endpoint


def test_devtools_view_snippets_render_nested_object_schema_as_inline_types(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[Stack(DevtoolsNestedTypedRequest), Stack(DevtoolsNestedTypedResponse)],
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view")

    assert response.status_code == 200
    compiled = response.json()

    create_endpoint = next(
        item
        for item in compiled["endpoints"].values()
        if isinstance(item, dict)
        and item.get("method") == "POST"
        and (
            item.get("id", "").startswith("DevtoolsNestedTypedRequest_")
            or item.get("id") == "DevtoolsNestedTypedRequest"
        )
        and item.get("path", "").endswith("/devtools_nested_typed_request/create")
    )

    js_snippet = create_endpoint["snippets"]["javascript"]
    py_snippet = create_endpoint["snippets"]["python"]

    assert (
        "payload:{audit:{source:string,request_id:string},labels:Record<string,Array<string>>}"
        in js_snippet.replace(" ", "")
    )
    assert "payload={ payload: {" not in js_snippet
    assert "policy:{max_attempts:number/*int*/,strategy:string}" in js_snippet.replace(" ", "")
    assert "Record<string, unknown>" not in js_snippet
    assert (
        "payload={audit:{source:str,request_id:str},labels:dict[str,list[str]]}"
        in py_snippet.replace(" ", "")
    )
    assert "policy={max_attempts:int,strategy:str}" in py_snippet.replace(" ", "")
    assert "dict[str, Any]" not in py_snippet


def test_devtools_view_dedupes_duplicate_visible_snippet_sources():
    payload = _strict_payload_with_duplicate_visible_snippet_sources()
    compiled = compile_devtools_view(payload, _runtime_topology_for_strict_payload(payload))

    create_snippet = compiled["endpoints"]["Conversation.create"]["snippets"]

    assert create_snippet["javascript"].count("await Conversation.create(") == 1
    assert create_snippet["python"].count("Conversation.create(") == 1


def test_compile_devtools_view_prefers_surface_owner_model_over_first_related_method():
    payload = _strict_payload_with_duplicate_visible_snippet_sources()
    compiled = compile_devtools_view(payload, _runtime_topology_for_strict_payload(payload))

    endpoint = compiled["endpoints"]["Conversation.create"]

    assert endpoint["stack_id"] == "demo:MessageRun"
    assert endpoint["model_id"] == "demo:MessageRun"
    assert endpoint["source_model_id"] == "demo:Conversation"
    assert "Conversation.create" in compiled["models"]["demo:MessageRun"]["endpoint_ids"]
    assert "Conversation.create" not in compiled["models"]["demo:Conversation"]["endpoint_ids"]


def test_compile_devtools_view_normalizes_database_operations():
    payload = _strict_payload()
    compiled = compile_devtools_view(payload, _runtime_topology_for_strict_payload(payload))
    for endpoint in compiled["endpoints"].values():
        assert "database_operations" not in endpoint
        assert "route_variant" not in endpoint


def test_compile_devtools_view_adds_no_database_operations_for_a_mutating_endpoint():
    payload = _strict_payload()
    delete_endpoint = payload["endpoints"]["Conversation.delete"]

    compiled = compile_devtools_view(payload, _runtime_topology_for_strict_payload(payload))
    delete_endpoint = compiled["endpoints"]["Conversation.delete"]
    assert "database_operations" not in delete_endpoint
    assert delete_endpoint["autostart"] == []


def test_devtools_view_endpoint_database_operations_runtime_readonly_mutating_and_empty(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[
            Stack(RuntimeDevtoolsReadOnly),
            Stack(RuntimeDevtoolsMutating),
            RuntimeDevtoolsNoSession,
            Stack(RuntimeDevtoolsImplicitCommit),
        ]
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    compiled = response.json()
    endpoints = compiled["endpoints"]

    readonly_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "GET" and item["path"] == "/runtime_tools_readonly/by-name/{name}"
    )
    assert "database_operations" not in readonly_endpoint

    mutating_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "POST" and item["path"] == "/runtime_tools_mutating"
    )
    assert "database_operations" not in mutating_endpoint

    no_session_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "GET" and item["path"] == "/runtime_tools_no_session"
    )
    assert "database_operations" not in no_session_endpoint

    implicit_commit_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "DELETE" and item["path"] == "/runtime_tools_implicit_commit/{item_id}"
    )
    assert "database_operations" not in implicit_commit_endpoint


def test_devtools_view_endpoint_uses_fresh_cache_refresh(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Conversation])

    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key),
        payload,
        topology,
        app_graph=app.config.to_dict(),
    )

    counter = {"value": 0}

    original_refresh = runtime_tools_devtools.refresh_runtime_artifacts

    def _refresh_runtime_artifacts(_instance) -> None:
        counter["value"] += 1
        original_refresh(app)

    monkeypatch.setattr(
        runtime_tools_devtools, "refresh_runtime_artifacts", _refresh_runtime_artifacts
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    assert counter["value"] == 1


def test_devtools_view_serializes_callable_model_defaults(tmp_path: Path, monkeypatch):
    from stackemic import GET, BaseModel
    from stackemic.plugins.timestamps import Timestamps

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    class TimestampedConversation(BaseModel):
        __tablename__ = "timestamped_conversations"

        id: int

        @GET("")
        def list(self):
            return []

    app = _stackemic_with_runtime_tools(
        stacks=[Stack(TimestampedConversation)],
        plugins=[Timestamps()],
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    compiled = response.json()
    model_id = f"{TimestampedConversation.__module__}:{TimestampedConversation.__name__}"
    fields = compiled["models"][model_id]["fields"]
    created_at = next(field for field in fields if field["name"] == "created_at")
    updated_at = next(field for field in fields if field["name"] == "updated_at")

    assert created_at["default"] == "stackemic.core.models.base._utc_now"
    assert updated_at["default"] == "stackemic.core.models.base._utc_now"


def test_devtools_view_keeps_inputless_get_request_schema_null(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "1")
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Conversation])

    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    payload["endpoints"]["Agents.get"] = {
        "id": "Agents.get",
        "method": "GET",
        "path": "/api/agents",
        "summary": "List agents",
        "description": None,
        "tags": ["agents"],
        "path_params": [],
        "query_params": [],
        "path_param_schemas": {},
        "query_param_schemas": {},
        "request_required": False,
        "request_schema": None,
        "response_schema": {
            "type": "object",
            "additionalProperties": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "success_status": "200",
        "options": {},
        "error_contract": {},
        "related_methods": [
            {
                "model_id": "demo:Agents",
                "model_name": "Agents",
                "export_name": "Agents",
                "method_name": "get",
                "init_schema": None,
                "result_schema": None,
            }
        ],
    }
    payload["stacks"]["demo:Agents"] = {
        "export_name": "Agents",
        "model_name": "Agents",
        "module": "demo",
        "methods": {
            "get": {
                "endpoint_id": "Agents.get",
                "path": "/api/agents",
                "http_method": "GET",
                "path_params": [],
                "query_params": [],
                "path_param_schemas": {},
                "query_param_schemas": {},
                "has_body": False,
                "request_schema": None,
            }
        },
    }

    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key),
        payload,
        topology,
        app_graph=app.config.to_dict(),
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view")

    assert response.status_code == 200
    compiled = response.json()
    agents_endpoint = compiled["endpoints"]["Agents.get"]
    assert agents_endpoint["request_schema_resolved"] is None
    assert "active" not in agents_endpoint
    assert "inactive_error_code" not in agents_endpoint
    assert "inactive_reason_codes" not in agents_endpoint
    assert "validation" not in agents_endpoint


def test_devtools_view_endpoint_supports_etag_conditional_get(tmp_path: Path, monkeypatch) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Conversation])
    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key),
        payload,
        topology,
        app_graph=app.config.to_dict(),
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        first = client.get("/_stackemic/devtools/view")
        assert first.status_code == 200
        etag = first.headers.get("etag")
        assert isinstance(etag, str) and etag
        second = client.get("/_stackemic/devtools/view", headers={"If-None-Match": etag})
        assert second.status_code == 304


def test_devtools_view_reports_default_starlette_adapter_output(
    tmp_path: Path, monkeypatch
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Conversation])
    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key),
        payload,
        topology,
        app_graph=app.config.to_dict(),
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    compiled = response.json()
    assert compiled["version"] == 5
    assert compiled["primary_adapter_output"] == "starlette"
    assert compiled["source_artifacts_version"] == 3
    assert "fastmcp" not in compiled["adapters"]
    assert isinstance(compiled["plugin_states"], list)
    assert isinstance(compiled["plugin_diagnostics"], list)
    assert {
        plugin["name"]: plugin["source"]
        for plugin in compiled["plugins"].values()
        if plugin["scope"]["kind"] == "app"
    } == {
        "audit": "default",
        "cache": "default",
        "events": "default",
        "idempotency": "default",
        "logging": "default",
        "middleware": "default",
        "ratelimit": "default",
        "secure_headers": "default",
        "soft_delete": "default",
        "telemetry": "default",
        "timestamps": "default",
        "route_watcher": "default",
    }
    for plugin in compiled["plugins"].values():
        assert isinstance(plugin["options"], dict)
        assert isinstance(plugin["requirements"], list)
    starlette_exposures = [
        exposure
        for by_output in compiled["endpoint_exposure"].values()
        for exposure in by_output.get("starlette", [])
    ]
    assert starlette_exposures
    assert all(exposure["visible"] is True for exposure in starlette_exposures)
    starlette_document = compiled["adapter_documents"]["starlette"]
    http_entities = [
        entity for entity in starlette_document["entities"] if entity["kind"] == "http.operation"
    ]
    assert http_entities
    assert http_entities[0]["native_contract"]["method"] in {"GET", "POST", "DELETE"}
    for entity in http_entities:
        endpoint_id = compiled["route_endpoint_ids"][entity["route_id"]]
        endpoint = compiled["endpoints"][endpoint_id]
        assert entity["native_contract"]["path"] == endpoint["path"]
        assert entity["native_contract"]["method"] == endpoint["method"]
    assert "operation" in http_entities[0]["native_contract"]
    entity_ids = {entity["id"] for entity in http_entities}
    assert all(
        exposure["metadata"]["documentation_entity_id"] in entity_ids
        for exposure in starlette_exposures
    )


def test_devtools_view_reports_starlette_and_fastmcp_outputs(tmp_path: Path, monkeypatch) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    from stackemic.adapters.fastmcp import FastMCPAdapter

    app = _stackemic_with_runtime_tools(
        stacks=[Conversation],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    app.fastmcp.server(
        "default",
        endpoints={"Conversation.create": {}, "Conversation.delete": {}},
    )
    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key),
        payload,
        topology,
        app_graph=app.config.to_dict(),
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    compiled = response.json()
    assert compiled["version"] == 5
    assert compiled["primary_adapter_output"] == "starlette"
    assert compiled["adapters"]["fastmcp"]["kind"] == "server"
    fastmcp_transports = compiled["adapters"]["fastmcp"]["metadata"]["servers"]["default"][
        "transports"
    ]
    assert fastmcp_transports["streamable-http"]["path"] == "/mcp/default"
    assert fastmcp_transports["sse"]["path"] == "/mcp/default/sse"
    assert fastmcp_transports["stdio"]["command_template"][0] == "stackemic-fastmcp"
    assert fastmcp_transports["in-process"]["available"] is True
    assert compiled["adapters"]["fastmcp"]["metadata"]["servers"]["default"]["routes"]
    fastmcp_exposures = [
        exposure
        for by_output in compiled["endpoint_exposure"].values()
        for exposure in by_output.get("fastmcp", [])
    ]
    assert fastmcp_exposures
    assert all(exposure["visible"] is True for exposure in fastmcp_exposures)
    fastmcp_document = compiled["adapter_documents"]["fastmcp"]
    tool_entities = [
        entity for entity in fastmcp_document["entities"] if entity["kind"] == "mcp.tool"
    ]
    assert tool_entities
    native_tool = tool_entities[0]["native_contract"]
    assert native_tool["name"]
    assert isinstance(native_tool["inputSchema"], dict)
    tool_ids = {entity["id"] for entity in tool_entities}
    assert all(
        exposure["metadata"]["documentation_entity_id"] in tool_ids
        for exposure in fastmcp_exposures
    )
    assert any(
        entity_id in tool_ids
        for endpoint in compiled["endpoints"].values()
        for entity_id in endpoint["adapter_entity_ids"].get("fastmcp", [])
    )


def test_devtools_view_reports_fastapi_primary_and_fastmcp_output(
    tmp_path: Path, monkeypatch
) -> None:
    pytest.importorskip("stackemic.adapters.fastapi")
    from stackemic.adapters.fastapi import FastAPIAdapter
    from stackemic.adapters.fastmcp import FastMCPAdapter

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[Conversation],
        adapters=[FastAPIAdapter(), FastMCPAdapter()],
    )
    app.fastmcp.server(
        "default",
        endpoints={"Conversation.create": {}, "Conversation.delete": {}},
    )
    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key), payload, topology, app_graph=app.config.to_dict()
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    compiled = response.json()
    assert compiled["version"] == 5
    assert compiled["primary_adapter_output"] == "fastapi"
    assert compiled["adapters"]["fastapi"]["kind"] == "asgi"
    assert compiled["adapters"]["fastmcp"]["kind"] == "server"
    fastmcp_transports = compiled["adapters"]["fastmcp"]["metadata"]["servers"]["default"][
        "transports"
    ]
    assert fastmcp_transports["streamable-http"]["path"] == "/mcp/default"
    assert fastmcp_transports["sse"]["path"] == "/mcp/default/sse"
    assert fastmcp_transports["stdio"]["command_template"][0] == "stackemic-fastmcp"
    assert fastmcp_transports["in-process"]["available"] is True
    assert compiled["adapters"]["fastmcp"]["metadata"]["servers"]["default"]["routes"]
    fastmcp_exposures = [
        exposure
        for by_output in compiled["endpoint_exposure"].values()
        for exposure in by_output.get("fastmcp", [])
    ]
    assert fastmcp_exposures
    assert all(exposure["visible"] is True for exposure in fastmcp_exposures)


def test_devtools_view_reports_stack_scoped_fastmcp_plugin_application(
    tmp_path: Path, monkeypatch
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    from stackemic import Stack
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class ScopedVisible(BaseModel):
        __tablename__ = "scoped_visible"

        @GET("")
        def list(self):
            return {"stack": "visible"}

        @GET("hidden")
        def hidden(self):
            return {"stack": "hidden"}

    class ScopedOther(BaseModel):
        __tablename__ = "scoped_other"

        @GET("")
        def list(self):
            return {"stack": "other"}

    VisibleStack = Stack(ScopedVisible, plugins=[])
    OtherStack = Stack(ScopedOther)
    app = _stackemic_with_runtime_tools(
        stacks=[VisibleStack, OtherStack],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    app.fastmcp.server(
        "default",
        endpoints={"ScopedVisible.list": {}, "ScopedVisible.hidden": {"enabled": False}},
    )
    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    payload = _strict_payload()
    artifact_path = (
        get_project_cache_dir_by_key(str(app.runtime_project_ref.key)) / "stackemic.artifacts.json"
    )
    _write_artifacts(artifact_path, payload)
    topology = _runtime_topology_for_strict_payload(payload, app=app)
    _write_devtools_view_cache(
        str(app.runtime_project_ref.key), payload, topology, app_graph=app.config.to_dict()
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    compiled = response.json()
    assert compiled["version"] == 5
    default_plugin_names = {
        plugin["name"] for plugin in compiled["plugins"].values() if plugin["source"] == "default"
    }
    assert default_plugin_names == {
        "audit",
        "cache",
        "events",
        "idempotency",
        "logging",
        "middleware",
        "ratelimit",
        "secure_headers",
        "soft_delete",
        "telemetry",
        "timestamps",
        "route_watcher",
    }
    fastmcp_transports = compiled["adapters"]["fastmcp"]["metadata"]["servers"]["default"][
        "transports"
    ]
    assert fastmcp_transports["streamable-http"]["path"] == "/mcp/default"
    assert fastmcp_transports["sse"]["path"] == "/mcp/default/sse"
    assert fastmcp_transports["stdio"]["command_template"][0] == "stackemic-fastmcp"
    assert fastmcp_transports["in-process"]["available"] is True

    visible_endpoint = next(
        endpoint
        for endpoint in compiled["endpoints"].values()
        if endpoint["path"].endswith("/scoped_visible") and endpoint["method"] == "GET"
    )
    hidden_endpoint = next(
        endpoint
        for endpoint in compiled["endpoints"].values()
        if endpoint["path"].endswith("/scoped_visible/hidden") and endpoint["method"] == "GET"
    )
    other_endpoint = next(
        endpoint
        for endpoint in compiled["endpoints"].values()
        if endpoint["path"].endswith("/scoped_other") and endpoint["method"] == "GET"
    )

    stack_fastmcp_exposures = [
        exposure
        for by_output in compiled["endpoint_exposure"].values()
        for exposure in by_output.get("fastmcp", [])
    ]
    assert any(exposure["visible"] is True for exposure in stack_fastmcp_exposures)
    assert any(exposure["visible"] is False for exposure in stack_fastmcp_exposures)
    assert visible_endpoint["adapter_exposure"]["fastmcp"]
    assert hidden_endpoint["adapter_exposure"]["fastmcp"]
    assert all(item["visible"] is True for item in visible_endpoint["adapter_exposure"]["fastmcp"])
    assert all(item["visible"] is False for item in hidden_endpoint["adapter_exposure"]["fastmcp"])
    assert "fastmcp" not in other_endpoint["adapter_exposure"]
    assert "fastmcp" not in other_endpoint["adapter_entity_ids"]
    assert compiled["adapters"]["fastmcp"]["metadata"]["servers"]["default"]["routes"]
