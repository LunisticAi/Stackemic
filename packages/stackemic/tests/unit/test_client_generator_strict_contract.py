from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import AsyncIterator

import pytest
from stackemic import GET, POST, STREAM, BaseModel, DownloadFile, Stack
from stackemic.runtime.codegen.artifacts.client_generation.artifacts_contract import (
    assert_strict_artifact_v3,
    compute_artifact_etag,
)
from stackemic.runtime.codegen.artifacts.client_generation.export import write as artifact_write
from stackemic.runtime.codegen.artifacts.client_generation.export.catalog_build import (
    build_model_catalog,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.emit_json import (
    emit_json_for_stack,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.openapi_build import (
    build_openapi,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.stacks import (
    build_stack_artifacts,
)
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
)
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    generate_typescript as _generate_typescript,
)
from stackemic.runtime.devtools.devtools_view import compile_devtools_view
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column
from stackemic.tooling.analysis.metadata_types import (
    MetadataSource,
    metadata_snapshot_from_artifact_v3,
)


def _registered_stack_catalog(*model_ids: str) -> dict[str, dict[str, object]]:
    """Stack catalog entries for stacks registered directly on their model."""
    return {
        model_id: {
            "export_name": model_id.split(":")[-1],
            "primary_model_id": model_id,
            "model_ids": [model_id],
        }
        for model_id in model_ids
    }


def generate_typescript(manifest: dict, **kwargs):
    output_dir = Path(kwargs["output_dir"])
    normalized_manifest = {
        "application": {
            "id": "strict-contract-tests",
            "root": str(output_dir),
        },
        "applications": {},
        **manifest,
    }
    return _generate_typescript(normalized_manifest, **kwargs)


def _runtime_topology_for_strict_payload(payload: dict) -> dict:
    endpoint_ids = list((payload.get("endpoints") or {}).keys())
    stack_ids = list((payload.get("stacks") or {}).keys())
    return {
        "version": 2,
        "generated_at": payload.get("generated_at", ""),
        "app_name": "app",
        "project_key": "app",
        "primary_adapter_output": "starlette",
        "adapters": {
            "starlette": {
                "output_name": "starlette",
                "adapter_name": "starlette",
                "kind": "asgi",
                "is_primary": True,
                "route_count": len(endpoint_ids),
                "visible_route_count": len(endpoint_ids),
                "exposure_count": 0,
                "entity_count": 0,
                "visible_entity_count": 0,
                "transports": ["http"],
                "metadata": {},
            },
        },
        "adapter_documents": {
            "starlette": {
                "version": 1,
                "output_name": "starlette",
                "adapter_name": "starlette",
                "title": "Starlette",
                "description": "",
                "status": "configured",
                "catalog_scope": "managed",
                "packages": [],
                "requirements": [],
                "surfaces": [],
                "entities": [],
            }
        },
        "plugins": {},
        "stacks": {
            stack_id: {
                "id": stack_id,
                "stack_name": stack_id.split(":")[-1],
                "stack_scope_id": None,
                "plugin_application_ids": [],
            }
            for stack_id in stack_ids
        },
        "endpoint_exposure": {endpoint_id: {} for endpoint_id in endpoint_ids},
        "endpoint_adapter_entities": {endpoint_id: {} for endpoint_id in endpoint_ids},
        "route_endpoint_ids": {endpoint_id: endpoint_id for endpoint_id in endpoint_ids},
        "native_routes": {
            endpoint_id: {
                "method": payload["endpoints"][endpoint_id]["method"],
                "path": payload["endpoints"][endpoint_id]["path"],
            }
            for endpoint_id in endpoint_ids
        },
    }


def test_python_generator_emits_strict_v3_contract(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/items": {
                "get": {
                    "operationId": "Item.list",
                    "responses": {"200": {"description": "ok"}},
                },
                "post": {
                    "operationId": "Item.create",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    },
                    "responses": {"201": {"description": "created"}},
                },
            }
        },
    }
    model_catalog = {
        "demo:Item": {
            "module": "demo",
            "name": "Item",
            "routes": {
                "list": {
                    "http_method": "GET",
                    "route": "",
                    "path": "/api/items",
                    "openapi_path": "/api/items",
                    "operation_id": "Item.list",
                },
                "create": {
                    "http_method": "POST",
                    "route": "",
                    "path": "/api/items",
                    "openapi_path": "/api/items",
                    "operation_id": "Item.create",
                },
            },
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = generate_typescript(
        {
            "application": {"id": "demo", "root": str(tmp_path)},
            "base_url": "/api",
        },
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    assert_strict_artifact_v3(payload)
    assert payload["version"] == 3
    assert "generated_at" in payload
    assert payload["application"] == {
        "id": "demo",
        "root": str(tmp_path.resolve()),
    }
    assert payload["applications"] == {}
    assert "base_url" in payload
    assert "endpoints" in payload
    assert "stacks" in payload
    assert "exports" in payload
    assert "models" in payload
    assert "schemas" in payload

    assert "endpoint_map" not in payload
    assert "manifest" not in payload

    for endpoint in payload["endpoints"].values():
        assert "related_methods" in endpoint
        assert isinstance(endpoint["related_methods"], list)
        for removed in (
            "active",
            "inactive_error_code",
            "inactive_reason_codes",
            "inactive_reason_details",
            "invocation_variants",
            "method_state",
            "validation",
        ):
            assert removed not in endpoint
        assert "bulk" not in endpoint["options"]
        assert "batch" not in endpoint["options"]
        required_keys = {
            "id",
            "method",
            "path",
            "summary",
            "description",
            "tags",
            "path_params",
            "query_params",
            "path_param_schemas",
            "query_param_schemas",
            "request_required",
            "request_schema",
            "response_schema",
            "response_transport",
            "stream_item_schema",
            "success_status",
            "options",
            "error_contract",
            "related_methods",
        }
        assert required_keys.issubset(set(endpoint.keys()))


def test_client_artifact_regeneration_is_stable_until_contract_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timestamps = iter(
        [
            datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
            datetime(2026, 8, 24, 8, 1, tzinfo=timezone.utc),
            datetime(2026, 8, 24, 8, 2, tzinfo=timezone.utc),
        ]
    )

    class SequencedDatetime:
        @classmethod
        def now(cls, tz=None):
            value = next(timestamps)
            return value if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(artifact_write, "datetime", SequencedDatetime)
    options = SimpleNamespace(
        emit_openapi_json=False,
        emit_router_json=False,
        strict=False,
    )
    common = {
        "output_dir": tmp_path,
        "strict_endpoints": {},
        "stacks": {},
        "export_aliases": {},
        "model_catalog": {},
        "schemas": {},
        "application": {"id": "demo", "root": "/tmp/demo"},
        "applications": {},
        "options": options,
        "openapi": None,
        "router": None,
    }

    artifact_write.write_client_artifacts(base_url="/api", **common)
    artifact_path = tmp_path / "stackemic.artifacts.json"
    first_content = artifact_path.read_text(encoding="utf-8")
    first_payload = json.loads(first_content)
    first_inode = artifact_path.stat().st_ino

    artifact_write.write_client_artifacts(base_url="/api", **common)
    second_content = artifact_path.read_text(encoding="utf-8")
    second_payload = json.loads(second_content)

    assert second_content == first_content
    assert second_payload["generated_at"] == first_payload["generated_at"]
    assert second_payload["etag"] == first_payload["etag"]
    assert artifact_path.stat().st_ino == first_inode

    artifact_write.write_client_artifacts(base_url="/v2", **common)
    changed_payload = json.loads(artifact_path.read_text(encoding="utf-8"))

    assert changed_payload["generated_at"] != first_payload["generated_at"]
    assert changed_payload["etag"] != first_payload["etag"]


def test_fresh_output_directories_share_one_contract_etag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timestamps = iter(
        [
            datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
            datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc),
        ]
    )

    class SequencedDatetime:
        @classmethod
        def now(cls, tz=None):
            value = next(timestamps)
            return value if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(artifact_write, "datetime", SequencedDatetime)
    common = {
        "strict_endpoints": {},
        "stacks": {},
        "export_aliases": {},
        "model_catalog": {},
        "schemas": {},
        "application": {"id": "demo", "root": "/tmp/demo"},
        "applications": {},
        "base_url": "/api",
        "options": SimpleNamespace(emit_openapi_json=False, emit_router_json=False, strict=False),
        "openapi": None,
        "router": None,
    }
    payloads = []
    for name in ("first-cache", "second-cache"):
        output_dir = tmp_path / name
        output_dir.mkdir()
        artifact_write.write_client_artifacts(output_dir=output_dir, **common)
        payloads.append(
            json.loads((output_dir / "stackemic.artifacts.json").read_text(encoding="utf-8"))
        )

    first, second = payloads
    assert first["generated_at"] != second["generated_at"]
    assert first["etag"] == second["etag"]
    contract = {key: value for key, value in first.items() if key not in {"generated_at", "etag"}}
    canonical = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert first["etag"] == sha256(canonical).hexdigest()


def test_artifact_etag_ignores_generation_metadata_of_preserved_applications() -> None:
    def preserved(generated_at: str, etag: str) -> dict:
        return {
            "version": 3,
            "generated_at": generated_at,
            "etag": etag,
            "application": {"id": "root", "root": "/tmp/root"},
            "applications": {
                "billing": {
                    "mode": "preserve",
                    "mount_path": "/billing",
                    "project_key": "billing",
                    "source_project_key": "billing",
                    "artifacts": {
                        "version": 3,
                        "generated_at": generated_at,
                        "etag": etag,
                        "base_url": "/billing",
                    },
                }
            },
        }

    first = compute_artifact_etag(preserved("2026-08-24T08:00:00Z", "a"))
    second = compute_artifact_etag(preserved("2026-08-24T09:00:00Z", "b"))
    assert first == second

    changed = preserved("2026-08-24T08:00:00Z", "a")
    changed["applications"]["billing"]["artifacts"]["base_url"] = "/invoices"
    assert compute_artifact_etag(changed) != first


def test_mapped_defaults_keep_artifact_bytes_stable_across_two_generations(
    tmp_path: Path,
) -> None:
    class Inventory(BaseModel):
        __tablename__ = "strict_stable_defaults"

        label: Mapped[str] = mapped_column(String(50), default="pending")
        count: Mapped[int] = mapped_column(Integer, default=0)
        active: Mapped[bool] = mapped_column(Boolean, default=False)
        server_count: Mapped[int] = mapped_column(Integer, server_default="7")
        required: Mapped[str] = mapped_column(String(50), nullable=False)

    options = SimpleNamespace(emit_openapi_json=False, emit_router_json=False, strict=False)
    artifact_path = tmp_path / "stackemic.artifacts.json"
    outputs = []
    for _ in range(2):
        catalog = build_model_catalog(object(), [Inventory], openapi={}, router={})
        artifact_write.write_client_artifacts(
            output_dir=tmp_path,
            strict_endpoints={},
            stacks={},
            export_aliases={},
            model_catalog=catalog,
            schemas={},
            application={"id": "stable", "root": str(tmp_path)},
            applications={},
            base_url="/api",
            options=options,
            openapi=None,
            router=None,
        )
        outputs.append(artifact_path.read_bytes())

    assert outputs[0] == outputs[1]
    payload = json.loads(outputs[0])
    fields = {
        field["name"]: field
        for field in payload["models"][f"{Inventory.__module__}:Inventory"]["fields"]
    }
    assert fields["label"]["default"] == "pending"
    assert fields["count"]["default"] == 0
    assert fields["active"]["default"] is False
    assert fields["server_count"]["default"] == "7"
    assert fields["required"]["default"] is None
    assert fields["required"]["required"] is True
    assert b"object at 0x" not in outputs[0]
    assert payload["etag"] == json.loads(outputs[1])["etag"]


def test_identical_schema_in_fresh_processes_keeps_artifact_etag(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path
from types import SimpleNamespace
from stackemic import BaseModel
from stackemic.schema import Mapped, String, mapped_column
from stackemic.runtime.codegen.artifacts.client_generation.export.catalog_build import build_model_catalog
from stackemic.runtime.codegen.artifacts.client_generation.export.write import write_client_artifacts

class Item(BaseModel):
    __tablename__ = "strict_fresh_process_defaults"
    name: Mapped[str] = mapped_column(String(50), default="new")

output_dir = Path(sys.argv[1])
write_client_artifacts(
    output_dir=output_dir,
    strict_endpoints={}, stacks={}, export_aliases={},
    model_catalog=build_model_catalog(object(), [Item], openapi={}, router={}),
    schemas={}, application={"id": "stable", "root": str(output_dir)},
    applications={}, base_url="/api",
    options=SimpleNamespace(emit_openapi_json=False, emit_router_json=False, strict=False),
    openapi=None, router=None,
)
"""
    path = tmp_path / "stackemic.artifacts.json"
    outputs = []
    for _ in range(2):
        subprocess.run(
            [sys.executable, "-c", script, str(tmp_path)], check=True, capture_output=True
        )
        outputs.append(path.read_bytes())
    assert outputs[0] == outputs[1]
    assert b"object at 0x" not in outputs[0]
    assert json.loads(outputs[0])["etag"] == json.loads(outputs[1])["etag"]


def test_catalog_uses_column_defaults_when_config_has_no_field_mapping() -> None:
    class LegacyShape(BaseModel):
        __tablename__ = "strict_stable_fallback"

        value: Mapped[int] = mapped_column(Integer, default=3)

        @classmethod
        def get_config(cls) -> SimpleNamespace:
            return SimpleNamespace()

    catalog = build_model_catalog(object(), [LegacyShape], openapi={}, router={})
    fields = {
        field["name"]: field for field in catalog[f"{LegacyShape.__module__}:LegacyShape"]["fields"]
    }
    assert fields["value"]["default"] == 3
    assert fields["value"]["required"] is False
    assert "object at 0x" not in json.dumps(catalog)


def test_shared_root_only_fixture_matches_python_generator_contract(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[4]
    fixture_path = (
        repository_root
        / "packages/clients/typescript/tests/fixtures/python-root-only-artifact.json"
    )
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    fixture_without_etag = {key: value for key, value in fixture.items() if key != "etag"}
    assert (
        fixture["etag"]
        == sha256(
            json.dumps(fixture_without_etag, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    )
    options = ClientGenerationOptions(
        base_url=fixture["base_url"],
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = _generate_typescript(
        {
            "application": fixture["application"],
            "applications": fixture["applications"],
            "base_url": fixture["base_url"],
        },
        openapi=None,
        router=None,
        model_catalog={},
        output_dir=tmp_path,
        options=options,
    )
    generated = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))

    assert_strict_artifact_v3(fixture)
    assert {
        key: value for key, value in generated.items() if key not in {"generated_at", "etag"}
    } == {key: value for key, value in fixture.items() if key not in {"generated_at", "etag"}}


def test_python_generator_emits_explicit_stream_item_contract(tmp_path: Path):
    stream_item_schema = {
        "type": "array",
        "items": {"type": "integer"},
    }
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/events": {
                "get": {
                    "operationId": "Events.watch",
                    "responses": {
                        "200": {
                            "description": "events",
                            "content": {
                                "text/event-stream": {
                                    "schema": stream_item_schema,
                                }
                            },
                        }
                    },
                }
            }
        },
    }
    model_catalog = {
        "demo:Events": {
            "module": "demo",
            "name": "Events",
            "routes": {
                "watch": {
                    "http_method": "GET",
                    "route": "",
                    "path": "/api/events",
                    "openapi_path": "/api/events",
                    "operation_id": "Events.watch",
                },
            },
        }
    }
    router = {
        "primary": {
            "methods": {
                "watch": {
                    "http_method": "GET",
                    "path": "/api/events",
                    "operation_id": "Events.watch",
                    "options": {"stream": True},
                }
            }
        }
    }

    summary = generate_typescript(
        {
            "application": {"id": "demo", "root": str(tmp_path)},
            "base_url": "/api",
        },
        openapi=openapi,
        router=router,
        model_catalog=model_catalog,
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    endpoint = payload["endpoints"]["Events.watch"]

    assert endpoint["response_transport"] == "sse"
    assert endpoint["stream_item_schema"] == stream_item_schema
    assert endpoint["response_schema"] is None
    assert endpoint["options"]["stream"] is True


def test_real_python_stream_preserves_async_transport_metadata(
    tmp_path: Path,
) -> None:
    class Event(BaseModel):
        __tablename__ = "strict_stream_events"
        id: int

        @STREAM
        @GET(autostart=["events", "metrics"])
        async def watch(self) -> AsyncIterator[dict[str, int]]:
            yield {"id": 1}

    stack_cls = Stack(Event)
    config = stack_cls.get_config(prefix="/api")
    openapi = build_openapi(
        Stack,
        [Event],
        base_url="/api",
        config_graph=config,
    )
    router = emit_json_for_stack(Stack, [Event], base_url="/api")
    catalog = build_model_catalog(
        Stack,
        [Event],
        base_url="/api",
        openapi=openapi,
        router=router,
    )

    operation = openapi["paths"]["/api/strict_stream_events/watch"]["get"]
    assert operation["x-stackemic-route"]["response_transport"] == "sse"
    assert operation["x-stackemic-route"]["autostart"] == ["events", "metrics"]
    assert operation["responses"]["200"]["content"]["text/event-stream"]["schema"] == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }

    router_method = router["primary"]["methods"]["watch"]
    assert router_method["options"]["stream"] is True
    assert router_method["options"]["is_async"] is True
    assert router_method["options"]["autostart"] == ["events", "metrics"]

    catalog_method = catalog[f"{Event.__module__}:Event"]["routes"]["watch"]
    assert catalog_method["stream"] is True
    assert catalog_method["is_async"] is True

    summary = generate_typescript(
        {
            "application": {
                "id": "real-python-stream",
                "root": str(tmp_path),
            },
            "base_url": "/api",
        },
        openapi=openapi,
        router=router,
        model_catalog=catalog,
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    artifact = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    assert_strict_artifact_v3(artifact)
    endpoint = artifact["endpoints"][operation["operationId"]]

    assert endpoint["response_transport"] == "sse"
    assert endpoint["stream_item_schema"] == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }
    assert endpoint["response_schema"] is None
    assert endpoint["options"]["stream"] is True
    assert endpoint["options"]["is_async"] is True
    assert endpoint["options"]["autostart"] == ["events", "metrics"]

    snapshot = metadata_snapshot_from_artifact_v3(
        artifact,
        source=MetadataSource(artifacts_path=tmp_path),
    )
    route = next(route for route in snapshot.routes if route.id == operation["operationId"])
    assert route.http_method == "GET"
    assert route.method_name == "watch"
    assert route.type_info["response_transport"] == "sse"
    assert route.type_info["stream_item_schema"] == endpoint["stream_item_schema"]
    assert route.raw == endpoint

    compiled = compile_devtools_view(artifact, _runtime_topology_for_strict_payload(artifact))
    assert compiled["endpoints"][operation["operationId"]]["autostart"] == [
        "events",
        "metrics",
    ]


def test_real_python_file_route_projects_binary_transport(tmp_path: Path) -> None:
    class Render(BaseModel):
        __tablename__ = "strict_file_renders"
        id: int

        @GET("artifact")
        def artifact(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"mp4", filename="deck.mp4")

        @POST("export")
        def export(self, name: str) -> DownloadFile:
            return DownloadFile.from_bytes(name.encode(), filename="export.csv")

    stack_cls = Stack(Render)
    config = stack_cls.get_config(prefix="/api")
    openapi = build_openapi(
        Stack,
        [Render],
        base_url="/api",
        config_graph=config,
    )
    router = emit_json_for_stack(Stack, [Render], base_url="/api")
    catalog = build_model_catalog(
        Stack,
        [Render],
        base_url="/api",
        openapi=openapi,
        router=router,
    )

    get_operation = openapi["paths"]["/api/strict_file_renders/artifact"]["get"]
    post_operation = openapi["paths"]["/api/strict_file_renders/export"]["post"]
    for operation in (get_operation, post_operation):
        assert operation["x-stackemic-route"]["response_transport"] == "binary"
        assert operation["x-stackemic-route"]["stream_item_schema"] is None
        assert operation["responses"] == {
            "200": {
                "description": "Successful Response",
                "content": {
                    "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
                },
            }
        }
    summary = generate_typescript(
        {
            "application": {
                "id": "real-python-file",
                "root": str(tmp_path),
            },
            "base_url": "/api",
        },
        openapi=openapi,
        router=router,
        model_catalog=catalog,
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    artifact = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    assert_strict_artifact_v3(artifact)
    for operation in (get_operation, post_operation):
        endpoint = artifact["endpoints"][operation["operationId"]]
        assert endpoint["response_transport"] == "binary"
        assert endpoint["response_schema"] == {"type": "string", "format": "binary"}
        assert endpoint["stream_item_schema"] is None
        assert endpoint["success_status"] == "200"
        assert endpoint["options"]["stream"] is False


def test_real_python_mutation_preserves_idempotency_client_metadata(tmp_path: Path) -> None:
    class Mutation(BaseModel):
        __tablename__ = "strict_idempotent_mutations"
        id: int

        @POST(idempotency={"scope": "tenant", "ttl_seconds": 60})
        def create(self, id: int) -> dict[str, int]:
            return {"id": id}

    stack_cls = Stack(Mutation)
    config = stack_cls.get_config(prefix="/api")
    openapi = build_openapi(
        Stack,
        [Mutation],
        base_url="/api",
        config_graph=config,
    )
    router = emit_json_for_stack(Stack, [Mutation], base_url="/api")
    catalog = build_model_catalog(
        Stack,
        [Mutation],
        base_url="/api",
        openapi=openapi,
        router=router,
    )
    summary = generate_typescript(
        {
            "application": {
                "id": "real-python-idempotency",
                "root": str(tmp_path),
            },
            "base_url": "/api",
        },
        openapi=openapi,
        router=router,
        model_catalog=catalog,
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    artifact = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    operation_id = openapi["paths"]["/api/strict_idempotent_mutations/create"]["post"][
        "operationId"
    ]
    endpoint = artifact["endpoints"][operation_id]

    assert endpoint["options"]["idempotency"] == {
        "enabled": True,
        "scope": "tenant",
        "ttl_seconds": 60,
    }
    assert_strict_artifact_v3(artifact)


def test_stack_artifacts_preserve_canonical_stack_identity() -> None:
    endpoint_registry = {
        "Run.start": {
            "id": "Run.start",
            "method": "POST",
            "path": "/runs/start",
            "pathParams": [],
            "queryParams": [],
            "pathParamSchemas": {},
            "queryParamSchemas": {},
            "hasBody": False,
            "requestRequired": False,
            "requestSchema": None,
            "responseSchema": {"type": "object"},
            "responseTransport": "json",
            "streamItemSchema": None,
        }
    }
    stack_catalog = {
        "demo:Run": {
            "export_name": "Workflow",
            "module": "demo.workflow",
            "primary_model_id": "demo:Run",
            "model_ids": ["demo:Run", "demo:Block"],
            "constellation_ids": ["plugins.audit:Audit"],
            "surface_ids": ["demo.surfaces:Health"],
            "endpoint_ids": ["Run.start"],
        }
    }

    stacks, _ = build_stack_artifacts(
        {
            "demo:Run": {
                "module": "demo",
                "name": "Run",
                "routes": {},
            }
        },
        stack_catalog,
        [("demo:Run", "RunStack")],
        endpoint_registry,
        "",
    )

    assert stacks["demo:Run"]["primary_model_id"] == "demo:Run"
    assert stacks["demo:Run"]["model_ids"] == ["demo:Run", "demo:Block"]
    assert stacks["demo:Run"]["constellation_ids"] == ["plugins.audit:Audit"]
    assert stacks["demo:Run"]["surface_ids"] == ["demo.surfaces:Health"]
    assert stacks["demo:Run"]["endpoint_ids"] == ["Run.start"]


def test_generator_enriches_missing_schemas_from_route_metadata(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/items": {
                "get": {
                    "operationId": "Item.list",
                    "responses": {
                        "200": {
                            "description": "ok",
                        }
                    },
                },
                "post": {
                    "operationId": "Item.create",
                    "responses": {
                        "201": {
                            "description": "created",
                        }
                    },
                },
            }
        },
    }
    model_catalog = {
        "demo:Item": {
            "module": "demo",
            "name": "Item",
            "routes": {
                "list": {
                    "http_method": "GET",
                    "path": "/api/items",
                    "openapi_path": "/api/items",
                    "operation_id": "Item.list",
                    "response_schema": {
                        "type": "array",
                        "items": {"type": "object", "properties": {"id": {"type": "integer"}}},
                    },
                },
                "create": {
                    "http_method": "POST",
                    "path": "/api/items",
                    "openapi_path": "/api/items",
                    "operation_id": "Item.create",
                    "has_body": True,
                    "request_schema": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}},
                        "required": ["name"],
                    },
                    "response_schema": {
                        "type": "object",
                        "properties": {"id": {"type": "integer"}},
                    },
                },
            },
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )
    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        stack_catalog=_registered_stack_catalog("demo:Item"),
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))

    create_ep = payload["endpoints"]["Item.create"]
    list_ep = payload["endpoints"]["Item.list"]
    assert create_ep["request_schema"] is not None
    assert create_ep["response_schema"] is not None
    assert list_ep["response_schema"] is not None


def test_generator_keeps_path_and_query_schema_out_of_request_body(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/items/{item_id}": {
                "get": {
                    "operationId": "Item.get",
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer"},
                        },
                        {
                            "name": "verbose",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "boolean"},
                        },
                        {
                            "name": "setup",
                            "in": "query",
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "revision": {"type": "integer"},
                                        },
                                        "required": ["revision"],
                                    }
                                }
                            },
                        },
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    model_catalog = {
        "demo:Item": {
            "module": "demo",
            "name": "Item",
            "routes": {
                "get": {
                    "http_method": "GET",
                    "path": "/api/items/{item_id}",
                    "openapi_path": "/api/items/{item_id}",
                    "operation_id": "Item.get",
                    "path_params": ["item_id"],
                    "query_params": ["verbose", "setup"],
                },
            },
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )
    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    get_ep = payload["endpoints"]["Item.get"]
    assert get_ep["request_schema"] is None
    assert get_ep["path_param_schemas"]["item_id"]["type"] == "integer"
    assert get_ep["query_param_schemas"]["verbose"]["type"] == "boolean"
    assert get_ep["query_param_schemas"]["setup"]["type"] == "object"
    assert get_ep["query_param_schemas"]["setup"]["x-stackemic-query-encoding"] == "json"
    get_method = payload["stacks"]["demo:Item"]["methods"]["get"]
    assert get_method["path_param_schemas"]["item_id"]["type"] == "integer"
    assert get_method["query_param_schemas"]["verbose"]["type"] == "boolean"
    assert get_method["query_param_schemas"]["setup"]["type"] == "object"
    assert get_method["query_param_schemas"]["setup"]["x-stackemic-query-encoding"] == "json"
    request_schema = get_method["request_schema"]
    assert isinstance(request_schema, dict)
    assert request_schema.get("properties", {}).get("item_id", {}).get("type") == "integer"
    assert request_schema.get("properties", {}).get("verbose", {}).get("type") == "boolean"
    assert request_schema.get("properties", {}).get("setup", {}).get("type") == "object"
    assert request_schema.get("required") == ["item_id", "setup"]


def test_generator_adds_default_error_contracts_from_endpoint_options(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/items": {
                "post": {
                    "operationId": "Item.create",
                    "responses": {
                        "200": {
                            "description": "created",
                        }
                    },
                }
            }
        },
    }
    model_catalog = {
        "demo:Item": {
            "module": "demo",
            "name": "Item",
            "routes": {
                "create": {
                    "http_method": "POST",
                    "path": "/api/items",
                    "openapi_path": "/api/items",
                    "operation_id": "Item.create",
                }
            },
        }
    }
    router = {
        "primary": {
            "methods": {
                "create": {
                    "http_method": "POST",
                    "path": "/api/items",
                    "operation_id": "Item.create",
                    "options": {
                        "validation": True,
                        "permissions": ["items:write"],
                    },
                }
            }
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )
    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=router,
        model_catalog=model_catalog,
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    create_ep = payload["endpoints"]["Item.create"]
    error_contract = create_ep["error_contract"]
    assert error_contract["422"]["description"] == "Validation failed"
    assert error_contract["401"]["description"] == "Unauthorized"
    assert error_contract["403"]["description"] == "Forbidden"


def test_generator_links_routes_by_fallback_when_operation_id_is_mismatched(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/items": {
                "get": {
                    "operationId": "Item.list_api",
                    "responses": {"200": {"description": "ok"}},
                },
                "post": {
                    "operationId": "Item.create_api",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "name": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "integer"},
                                        },
                                    }
                                }
                            },
                        },
                    },
                },
            }
        },
    }
    model_catalog = {
        "demo:Item": {
            "module": "demo",
            "name": "Item",
            "routes": {
                "list": {
                    "http_method": "GET",
                    "path": "/items",
                    "operation_id": "Item.list",
                    "openapi_path": "/api/items",
                },
                "create": {
                    "http_method": "POST",
                    "path": "/items",
                    "operation_id": "Item.create",
                    "openapi_path": "/api/items",
                    "request_schema": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}},
                    },
                    "response_schema": {
                        "type": "object",
                        "properties": {"id": {"type": "integer"}},
                    },
                },
            },
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        stack_catalog=_registered_stack_catalog("demo:Item"),
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))

    list_endpoint = payload["stacks"]["demo:Item"]["methods"]["list"]
    create_endpoint = payload["stacks"]["demo:Item"]["methods"]["create"]
    assert list_endpoint["endpoint_id"] == "Item.list_api"
    assert create_endpoint["endpoint_id"] == "Item.create_api"

    list_spec = payload["endpoints"]["Item.list_api"]
    create_spec = payload["endpoints"]["Item.create_api"]
    assert list_spec["related_methods"]
    assert create_spec["related_methods"]
    assert list_spec["related_methods"][0]["model_id"] == "demo:Item"
    assert create_spec["related_methods"][0]["model_id"] == "demo:Item"
    assert "invocation_variants" not in list_spec
    assert "invocation_variants" not in create_spec


def test_generator_synthesizes_stack_links_for_orphan_endpoints(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/runs/create": {
                "post": {
                    "operationId": "MessageRun_create",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "conversation_id": {"type": "string"},
                                        "content": {"type": "string"},
                                    },
                                    "required": ["conversation_id", "content"],
                                }
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "message_run_id": {"type": "string"},
                                        },
                                        "required": ["message_run_id"],
                                    }
                                }
                            },
                        }
                    },
                }
            }
        },
    }
    model_catalog = {}
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )
    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))

    model_id = "runtime.synthetic:MessageRun"
    assert model_id in payload["stacks"]
    assert payload["stacks"][model_id]["methods"]["create"]["endpoint_id"] == "MessageRun_create"
    assert any(value == model_id for value in payload["exports"].values())

    endpoint = payload["endpoints"]["MessageRun_create"]
    assert endpoint["request_schema"] is not None
    assert endpoint["response_schema"] is not None
    assert endpoint["related_methods"]
    assert endpoint["related_methods"][0]["model_id"] == model_id
    assert "invocation_variants" not in endpoint

    compiled = compile_devtools_view(payload, _runtime_topology_for_strict_payload(payload))
    python_snippet = compiled["endpoints"]["MessageRun_create"]["snippets"]["python"]
    javascript_snippet = compiled["endpoints"]["MessageRun_create"]["snippets"]["javascript"]
    assert "from runtime.synthetic import MessageRun" not in python_snippet
    assert "runtime.synthetic" not in python_snippet
    assert "MessageRun.create(conversation_id=str, content=str)" in python_snippet
    assert "requests.request(" not in python_snippet
    assert "import { MessageRun } from 'stackemic'" in javascript_snippet
    assert (
        "await MessageRun.create({ conversation_id: string, content: string });"
        in javascript_snippet
    )
    assert "stackemic.client.request(" not in javascript_snippet


def test_generator_prefers_stack_catalog_for_hybrid_endpoint_snippets(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/conversation/start": {
                "post": {
                    "operationId": "Conversation.start",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "prompt": {"type": "string"},
                                    },
                                    "required": ["prompt"],
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "run_id": {"type": "string"},
                                        },
                                        "required": ["run_id"],
                                    }
                                }
                            },
                        }
                    },
                }
            }
        },
    }
    model_catalog = {
        "demo:MessageRun": {
            "module": "demo.stacks.conversation_stack",
            "name": "MessageRun",
            "routes": {},
        },
        "demo:MessageBlock": {
            "module": "demo.stacks.conversation_stack",
            "name": "MessageBlock",
            "routes": {},
        },
    }
    stack_catalog = {
        "demo:MessageRun": {
            "name": "MessageRun",
            "export_name": "Conversation",
            "module": "demo.stacks.conversation_stack",
            "summary": "Conversation orchestration stack.",
            "description": "Coordinates runs and blocks.",
            "endpoint_ids": ["Conversation.start"],
        }
    }
    opts = ClientGenerationOptions(
        base_url="/api",
        emit_openapi_json=False,
        emit_router_json=False,
    )

    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=None,
        model_catalog=model_catalog,
        stack_catalog=stack_catalog,
        output_dir=tmp_path,
        options=opts,
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))

    assert "runtime.synthetic:Conversation" not in payload["stacks"]
    assert payload["stacks"]["demo:MessageRun"]["export_name"] == "ConversationStack"
    assert payload["stacks"]["demo:MessageRun"]["model_name"] == "Conversation"
    assert payload["exports"] == {"ConversationStack": "demo:MessageRun"}
    assert payload["stacks"]["demo:MessageRun"]["module"] == "demo.stacks.conversation_stack"
    assert (
        payload["stacks"]["demo:MessageRun"]["methods"]["start"]["endpoint_id"]
        == "Conversation.start"
    )

    compiled = compile_devtools_view(payload, _runtime_topology_for_strict_payload(payload))
    python_snippet = compiled["endpoints"]["Conversation.start"]["snippets"]["python"]
    assert "from demo.stacks.conversation_stack import Conversation" in python_snippet
    assert "Conversation.start(prompt=str)" in python_snippet
    assert "runtime.synthetic" not in python_snippet


def test_generator_ignores_removed_route_health_metadata(tmp_path: Path):
    openapi = {
        "openapi": "3.1.0",
        "paths": {
            "/api/items": {
                "get": {
                    "operationId": "Item.list",
                    "x-stackemic-route": {
                        "active": True,
                        "inactive_error_code": None,
                        "inactive_reason_codes": [],
                    },
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    summary = generate_typescript(
        {"base_url": "/api"},
        openapi=openapi,
        router=None,
        model_catalog={"demo:Item": {"name": "Item", "module": "demo", "routes": {}}},
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    payload = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    endpoint = payload["endpoints"]["Item.list"]
    for removed in (
        "active",
        "inactive_error_code",
        "inactive_reason_codes",
        "inactive_reason_details",
        "validation",
    ):
        assert removed not in endpoint
