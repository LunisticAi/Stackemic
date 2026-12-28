from __future__ import annotations

import pytest
from stackemic import POST, BaseModel, Stack
from stackemic.adapters.sdk.http import TransportInputError, _coerce_json_body
from stackemic.core.schema.endpoint import annotation_to_schema, schema_to_type_token
from stackemic.transport.endpoint import build_transport_contract


class _JsonRequest:
    headers = {"content-type": "application/json"}


def _route():
    class Items(BaseModel):
        __tablename__ = "explicit_collection_contract"

        @POST("create_many")
        def create_many(self, items: list[str]):
            return items

    return next(
        route
        for route in Stack(Items).get_config(prefix="/api").routes
        if route.method_name == "create_many"
    )


def test_generic_endpoint_schema_helpers_live_outside_methods_package():
    schema = annotation_to_schema(list[str])

    assert schema == {"type": "array", "items": {"type": "string"}}
    assert schema_to_type_token(schema, language="typescript") == "Array<string>"


def test_explicit_collection_parameter_is_an_ordinary_body_field():
    contract = build_transport_contract(_route())

    assert [parameter.name for parameter in contract.at("body")] == ["items"]
    assert contract.request_schema == {
        "type": "object",
        "properties": {"items": {"type": "array", "items": {"type": "string"}}},
        "required": ["items"],
    }


def test_top_level_json_array_no_longer_expands_into_repeated_calls():
    with pytest.raises(TransportInputError) as exc_info:
        _coerce_json_body(b'["a", "b"]', _route(), _JsonRequest())

    assert exc_info.value.code == "invalid_body_shape"


def test_json_object_keeps_explicit_collection_field():
    assert _coerce_json_body(b'{"items": ["a", "b"]}', _route(), _JsonRequest()) == {
        "items": ["a", "b"]
    }
