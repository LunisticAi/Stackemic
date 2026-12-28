from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel as PydanticBaseModel
from pydantic import ConfigDict
from stackemic.adapters.sdk import AdapterRouteExposure, VectorRuntimeMetadata, to_json_compatible


@dataclass
class _Payload:
    name: str
    count: int


@dataclass(frozen=True)
class _SetPayload:
    name: str
    count: int


class _ModelDumpValue:
    def model_dump(self):
        return {"nested": _Payload(name="widget", count=2)}


class _DictValue:
    def dict(self):
        return {"answer": 42}


class _PublicObject:
    def __init__(self) -> None:
        self.visible = _Payload(name="visible", count=1)
        self._hidden = "skip"

    def helper(self) -> str:
        return "ignored"


class _PathPayload(PydanticBaseModel):
    runtime_root: Path


class _Startup(PydanticBaseModel):
    managed_venv_root: Path


class _Setup(PydanticBaseModel):
    startup: _Startup


class _Details(PydanticBaseModel):
    revision: dict[str, _Setup]


class _CollectionPayload(PydanticBaseModel):
    runtime_roots: dict[str, list[Path]]
    generated_at: tuple[datetime, ...]


class _UnsupportedValue:
    __slots__ = ()


class _ExcludedPayload(PydanticBaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    visible: str
    secret: _UnsupportedValue
    __serialization_exclude__: ClassVar[frozenset[str]] = frozenset({"secret"})


def test_to_json_compatible_handles_model_dump() -> None:
    assert to_json_compatible(_ModelDumpValue()) == {"nested": {"name": "widget", "count": 2}}


def test_to_json_compatible_uses_json_mode_for_pydantic_path() -> None:
    payload = _PathPayload(runtime_root=Path("/tmp/runtime"))

    assert to_json_compatible(payload) == {"runtime_root": "/tmp/runtime"}


def test_to_json_compatible_uses_json_mode_for_nested_pydantic_models() -> None:
    payload = _Details(
        revision={"setup": _Setup(startup=_Startup(managed_venv_root=Path("/tmp/runtime")))}
    )

    assert to_json_compatible(payload) == {
        "revision": {
            "setup": {"startup": {"managed_venv_root": "/tmp/runtime"}},
        }
    }


def test_to_json_compatible_serializes_pydantic_mappings_and_sequences() -> None:
    payload = _CollectionPayload(
        runtime_roots={"local": [Path("/tmp/runtime"), Path("/tmp/cache")]},
        generated_at=(datetime(2026, 8, 25, 12, 30, tzinfo=timezone.utc),),
    )

    result = to_json_compatible(payload)

    assert result == {
        "runtime_roots": {"local": ["/tmp/runtime", "/tmp/cache"]},
        "generated_at": ["2026-08-25T12:30:00Z"],
    }
    json.dumps(result)


def test_to_json_compatible_excludes_pydantic_fields_before_serialization() -> None:
    payload = _ExcludedPayload(visible="safe", secret=_UnsupportedValue())

    assert to_json_compatible(payload) == {"visible": "safe"}


def test_to_json_compatible_handles_dataclass() -> None:
    assert to_json_compatible(_Payload(name="widget", count=2)) == {"name": "widget", "count": 2}


def test_to_json_compatible_handles_dict_list_tuple_set() -> None:
    value = {
        1: [
            _Payload(name="a", count=1),
            (_Payload(name="b", count=2),),
            {_SetPayload(name="c", count=3)},
        ]
    }

    result = to_json_compatible(value)

    assert result == {
        "1": [
            {"name": "a", "count": 1},
            [{"name": "b", "count": 2}],
            [{"name": "c", "count": 3}],
        ]
    }


def test_to_json_compatible_handles_bytes_and_public_object() -> None:
    assert to_json_compatible(b"hello") == "hello"
    assert to_json_compatible(_PublicObject()) == {"visible": {"name": "visible", "count": 1}}


def test_to_json_compatible_handles_dict_method() -> None:
    assert to_json_compatible(_DictValue()) == {"answer": 42}


def test_to_json_compatible_handles_adapter_route_exposure() -> None:
    exposure = AdapterRouteExposure(
        route_id="route-1",
        output_name="starlette",
        adapter_name="starlette",
        surface_name="default",
        transport="http",
        visible=True,
        kind="http",
        name="users.list",
        tags=("users", "list"),
        description="List users",
        metadata={"annotations": {"readOnlyHint": True}},
    )

    assert to_json_compatible(exposure) == {
        "route_id": "route-1",
        "output_name": "starlette",
        "adapter_name": "starlette",
        "surface_name": "default",
        "transport": "http",
        "visible": True,
        "kind": "http",
        "name": "users.list",
        "tags": ["users", "list"],
        "description": "List users",
        "metadata": {"annotations": {"readOnlyHint": True}},
    }


def test_to_json_compatible_handles_vector_runtime_metadata() -> None:
    metadata = VectorRuntimeMetadata(
        model_name="ArticleChunk",
        table_name="articles_chunks",
        provider="lancedb",
        source_model="Article",
        indexes=("articles_chunks",),
        readiness="ready",
    )

    assert to_json_compatible(metadata) == {
        "model_name": "ArticleChunk",
        "table_name": "articles_chunks",
        "field": None,
        "dimension": None,
        "embedding_name": None,
        "embedding_provider": None,
        "embedding_model": None,
        "embedding_revision": None,
        "embedding_fingerprint": None,
        "schema_fingerprint": None,
        "metric": "cosine",
        "provider": "lancedb",
        "source_model": "Article",
        "indexes": ["articles_chunks"],
        "readiness": "ready",
    }


def test_uuid_values_and_keys_are_json_text() -> None:
    import json
    import uuid

    from stackemic.adapters.sdk import to_json_compatible

    key = uuid.UUID("0f8fad5b-d9cb-469f-a165-70867728950e")
    payload = to_json_compatible({"id": key, "items": [key], key: 1})
    assert payload == {"id": str(key), "items": [str(key)], str(key): 1}
    assert json.loads(json.dumps(payload)) == payload
