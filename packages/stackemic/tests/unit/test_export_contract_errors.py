from __future__ import annotations

import json
from typing import NoReturn

import pytest
from stackemic import GET, BaseModel, Stack
from stackemic.runtime.codegen.artifacts.client_generation.export import (
    catalog_build,
    emit_json,
    openapi_build,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.errors import ExportMetadataError


def test_emit_json_raises_export_metadata_error(monkeypatch) -> None:
    def _raise(*_args, **_kwargs):
        raise RuntimeError("bad")

    monkeypatch.setattr(emit_json, "build_runtime_snapshot", _raise)

    with pytest.raises(ExportMetadataError) as exc:
        emit_json.emit_json_for_stack(object(), [object()])

    assert exc.value.code == "export_metadata_failed"
    assert exc.value.details == {"exception_type": "RuntimeError"}


def test_openapi_build_raises_export_metadata_error(monkeypatch) -> None:
    def _raise(*_args, **_kwargs):
        raise ValueError("bad-openapi")

    monkeypatch.setattr(openapi_build, "_collect_mapping_targets", _raise)

    with pytest.raises(ExportMetadataError) as exc:
        openapi_build.build_openapi(object(), [object()])

    assert exc.value.code == "export_metadata_failed"
    assert exc.value.details is not None
    assert isinstance(exc.value.details.get("exception_type"), str)


def test_unsupported_return_annotation_fails_with_actionable_error() -> None:
    class UnsupportedResult:
        pass

    class Item(Stack(BaseModel)):
        __tablename__ = "unsupported_return_items"

        @GET("result")
        def result(self) -> UnsupportedResult:
            return UnsupportedResult()

    with pytest.raises(ExportMetadataError, match="Unsupported return annotation") as exc:
        openapi_build.build_openapi(Stack, [Item])

    assert exc.value.details is not None
    assert exc.value.details["endpoint"] == "Item.result"
    assert "UnsupportedResult" in exc.value.details["annotation"]


def test_no_return_annotation_exports_impossible_success_schema() -> None:
    class Item(Stack(BaseModel)):
        __tablename__ = "no_return_items"

        @GET("boom")
        def boom(self) -> NoReturn:
            raise RuntimeError("boom")

    payload = openapi_build.build_openapi(Stack, [Item])

    operation = next(
        item["get"] for path, item in payload["paths"].items() if path.endswith("/boom")
    )
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema == {"not": {}}


def test_model_catalog_serializes_non_json_defaults() -> None:
    class _CallableDefault:
        def __call__(self) -> str:
            return "generated"

    class Example:
        __module__ = "tests.export"
        __name__ = "Example"
        __tablename__ = "examples"

        @classmethod
        def get_config(cls) -> dict[str, object]:
            return {
                "table_name": "examples",
                "http_methods": {},
                "fields": {
                    "token": {
                        "python_type": str,
                        "required": False,
                        "default": _CallableDefault(),
                    }
                },
            }

    catalog = catalog_build.build_model_catalog(
        object(),
        [Example],
        openapi={},
        router={},
    )
    json.dumps(catalog)
    default_value = catalog["tests.export:Example"]["fields"][0]["default"]
    assert isinstance(default_value, str)


def test_model_catalog_rejects_opaque_defaults_without_serializing_addresses() -> None:
    class Example:
        __module__ = "tests.export"
        __tablename__ = "opaque_defaults"

        @classmethod
        def get_config(cls) -> dict[str, object]:
            return {
                "fields": {"token": {"type": "str", "default": object()}},
                "http_methods": {},
            }

    with pytest.raises(ExportMetadataError) as exc:
        catalog_build.build_model_catalog(object(), [Example], openapi={}, router={})
    assert str(exc.value.__cause__) == "Unsupported catalog value: builtins.object"


def test_catalog_build_preserves_canonical_and_sibling_routes_from_iter_routes() -> None:
    class _Route:
        def __init__(self, method_name: str, http_method: str, path: str) -> None:
            self.method_name = method_name
            self.http_method = http_method
            self.path = path
            self.doc = {}
            self.is_async = False
            self.handler = lambda: None

    class _Cfg:
        def iter_routes(self):
            return [
                _Route("list", "GET", "/api/test-modes"),
                _Route("resolve", "POST", "/api/test-modes/resolve"),
                _Route("bulk_resolve", "POST", "/api/test-modes/bulk_resolve"),
                _Route("batch_resolve", "POST", "/api/test-modes/batch_resolve"),
                _Route("stream_resolve", "GET", "/api/test-modes/stream_resolve"),
            ]

    class SiblingModeStack:
        __module__ = "tests.fake"
        __name__ = "SiblingModeStack"
        __tablename__ = "test_mode_stack"
        __annotations__ = {"id": int}

        @staticmethod
        def get_config():
            return _Cfg()

    out = catalog_build.build_model_catalog(
        object(),
        [SiblingModeStack],
        base_url="/api",
        openapi={},
        router={},
    )

    routes = out["tests.fake:SiblingModeStack"]["routes"]
    assert {"list", "resolve", "bulk_resolve", "batch_resolve", "stream_resolve"}.issubset(
        set(routes.keys())
    )
