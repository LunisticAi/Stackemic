from __future__ import annotations

import json
from typing import Annotated, Any

import pytest
from pydantic import BaseModel as PydanticModel
from pydantic import Field
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.errors import ValidationError
from stackemic.core.execution.policies.contracts import PolicyContext
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.runtime.serve.execution import payload as payload_module
from stackemic.runtime.serve.execution.payload import (
    callable_input_contract,
    merge_request_inputs,
    normalize_payload,
    normalize_private_payload,
    resolve_max_body_bytes,
)
from stackemic.storage.upload import UploadFile


def _route_spec(
    *,
    http_method: str = "POST",
    strict_body: bool = False,
    strict_query: bool = False,
    max_body_bytes: int | None = None,
    parameters: dict | None = None,
) -> RouteSpec:
    return RouteSpec(
        id="x:POST:/x",
        owner="X",
        path="/x",
        http_method=http_method,
        method_name="create",
        type_info=TypeInfo(parameters=parameters or {"name": str, "limit": int}),
        options=RouteOptions(
            strict_body=strict_body,
            strict_query=strict_query,
            max_body_bytes=max_body_bytes,
        ),
    )


def _handler(self, name: str, limit: int, **kwargs) -> dict[str, object]:
    return {"name": name, "limit": limit, **kwargs}


def test_merge_request_inputs_detects_collisions() -> None:
    body = {"name": "x"}
    query = {"name": "query"}
    path = {"id": "1"}

    with pytest.raises(ValidationError) as exc:
        merge_request_inputs(body, query, path, _route_spec())

    assert exc.value.code == "ambiguous_request_inputs"
    assert exc.value.details["errors"] == [
        {
            "code": "ambiguous_field",
            "message": "Field appears in multiple request sources",
            "field": "name",
        }
    ]


def test_merge_request_inputs_merge_without_collision() -> None:
    spec = _route_spec(http_method="GET")
    body: dict[str, object] = {}
    query = {"name": "x", "limit": "1"}
    path: dict[str, object] = {}

    merged = merge_request_inputs(body, query, path, spec)

    assert merged == {"name": "x", "limit": "1"}


def test_merge_request_inputs_rejects_body_owned_field_from_query() -> None:
    spec = _route_spec(parameters={"name": str})

    with pytest.raises(ValidationError) as exc:
        merge_request_inputs({}, {"name": "query-smuggled"}, {}, spec)

    assert exc.value.code == "request_transport_mismatch"
    assert exc.value.details == {
        "errors": [
            {
                "code": "wrong_location",
                "message": "Expected field in body, not query",
                "field": "name",
            }
        ]
    }


def test_resolve_max_body_bytes_falls_back_to_default() -> None:
    spec = _route_spec(max_body_bytes=None)
    assert resolve_max_body_bytes(spec, 1024) == 1024


def test_resolve_max_body_bytes_accepts_override() -> None:
    spec = _route_spec(max_body_bytes=2048)
    assert resolve_max_body_bytes(spec, 1024) == 2048


def test_resolve_max_body_bytes_rejects_invalid_override_type() -> None:
    spec = _route_spec(max_body_bytes="bad" if False else object())
    with pytest.raises(ValueError, match="must be an integer"):
        resolve_max_body_bytes(spec, 1024)


def test_normalize_payload_enforces_strict_body_and_query() -> None:
    spec = _route_spec(strict_body=True, strict_query=True, parameters={"name": str, "limit": int})
    body_strict_payload = {
        "name": "x",
        "unexpected_body": "bad",
        "limit": "3",
        "bad_query": "1",
    }
    with pytest.raises(ValidationError, match="Unknown body fields"):
        normalize_payload(
            body_strict_payload,
            query_keys={"limit"},
            route_spec=spec,
            method_handler=_handler,
        )

    with pytest.raises(ValidationError, match="Unknown query parameters"):
        normalize_payload(
            {"name": "x", "limit": "3", "bad_query": "1"},
            query_keys={"bad_query"},
            route_spec=spec,
            method_handler=_handler,
        )


def test_normalize_payload_applies_type_coercion() -> None:
    spec = _route_spec(parameters={"limit": int, "name": str, "active": bool}, strict_query=True)
    normalized = normalize_payload(
        {"limit": "5", "name": "alpha", "active": "true"},
        query_keys={"limit", "active"},
        route_spec=spec,
        method_handler=_handler,
    )

    assert normalized["limit"] == 5
    assert normalized["active"] is True


class SetupRevisionRef(PydanticModel):
    setup_id: str
    revision: int
    setup_sha256: str


def test_normalize_payload_decodes_structured_query_json() -> None:
    setup = {
        "setup_id": "agno-local",
        "revision": 1,
        "setup_sha256": "0" * 64,
    }
    model_spec = _route_spec(http_method="GET", parameters={"setup": SetupRevisionRef})
    mapping_spec = _route_spec(http_method="GET", parameters={"setup": dict[str, int]})

    model_payload = normalize_payload(
        {"setup": json.dumps(setup)},
        query_keys={"setup"},
        route_spec=model_spec,
        method_handler=lambda self, setup: setup,
    )
    mapping_payload = normalize_payload(
        {"setup": '{"revision": 1}'},
        query_keys={"setup"},
        route_spec=mapping_spec,
        method_handler=lambda self, setup: setup,
    )

    assert model_payload == {"setup": SetupRevisionRef(**setup)}
    assert mapping_payload == {"setup": {"revision": 1}}


def test_normalize_payload_keeps_untyped_query_scalar() -> None:
    spec = _route_spec(http_method="GET", parameters={"current_user": Any})

    normalized = normalize_payload(
        {"current_user": "client-value"},
        query_keys={"current_user"},
        route_spec=spec,
        method_handler=lambda self, current_user: current_user,
    )

    assert normalized == {"current_user": "client-value"}


def test_normalize_payload_rejects_malformed_structured_query_json() -> None:
    spec = _route_spec(http_method="GET", parameters={"setup": SetupRevisionRef})

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {"setup": "{not-json"},
            query_keys={"setup"},
            route_spec=spec,
            method_handler=lambda self, setup: setup,
        )

    assert exc.value.code == "request_validation_failed"
    assert exc.value.details["errors"][0]["field"] == "setup"
    assert exc.value.details["errors"][0]["code"] == "json_invalid"
    assert "{not-json" not in str(exc.value.details)


def test_normalize_payload_validates_decoded_structured_query_json() -> None:
    spec = _route_spec(http_method="GET", parameters={"setup": SetupRevisionRef})

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {"setup": '{"setup_id":"agno-local","revision":"bad"}'},
            query_keys={"setup"},
            route_spec=spec,
            method_handler=lambda self, setup: setup,
        )

    assert exc.value.code == "request_validation_failed"
    assert exc.value.details["errors"][0]["field"] == "setup.revision"
    assert exc.value.details["errors"][0]["code"] == "int_parsing"


def test_normalize_payload_does_not_decode_body_json_strings() -> None:
    spec = _route_spec(http_method="POST", parameters={"setup": SetupRevisionRef})

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {"setup": '{"setup_id":"agno-local","revision":1,"setup_sha256":"hash"}'},
            query_keys=set(),
            route_spec=spec,
            method_handler=lambda self, setup: setup,
        )

    assert exc.value.code == "request_validation_failed"
    assert exc.value.details["errors"][0]["code"] == "model_type"


def test_normalize_payload_collapses_repeated_scalar_query_values_only() -> None:
    spec = _route_spec(
        http_method="GET",
        parameters={"name": str | None},
    )

    normalized = normalize_payload(
        {"name": ["first", "second"]},
        query_keys={"name"},
        route_spec=spec,
        method_handler=lambda self, name=None: name,
    )

    assert normalized == {"name": "second"}

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {"name": ["first", "second"]},
            query_keys=set(),
            route_spec=spec,
            method_handler=lambda self, name=None: name,
        )

    assert exc.value.code == "request_validation_failed"


def test_normalize_payload_enforces_annotated_constraints() -> None:
    spec = _route_spec(
        parameters={"limit": Annotated[int, Field(ge=1, le=500)]},
        strict_query=True,
    )

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {"limit": "0"},
            query_keys={"limit"},
            route_spec=spec,
            method_handler=lambda self, limit: limit,
        )

    assert exc.value.code == "request_validation_failed"


def test_normalize_payload_coerces_and_validates_path_parameters() -> None:
    spec = _route_spec(
        parameters={"item_id": Annotated[int, Field(ge=1, le=500)]},
    )

    normalized = normalize_payload(
        {"item_id": "42"},
        query_keys=set(),
        path_keys={"item_id"},
        route_spec=spec,
        method_handler=lambda self, item_id: item_id,
    )

    assert normalized == {"item_id": 42}

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {"item_id": "0"},
            query_keys=set(),
            path_keys={"item_id"},
            route_spec=spec,
            method_handler=lambda self, item_id: item_id,
        )

    assert exc.value.code == "request_validation_failed"
    assert exc.value.details["errors"][0]["field"] == "item_id"


def test_normalize_payload_rejects_missing_required_parameters() -> None:
    spec = _route_spec(parameters={"limit": int}, strict_query=True)

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {},
            query_keys=set(),
            route_spec=spec,
            method_handler=lambda self, limit: limit,
        )

    assert exc.value.code == "missing_required_parameters"
    assert exc.value.details == {
        "errors": [{"code": "required", "message": "Field is required", "field": "limit"}]
    }


def test_normalize_private_payload_preserves_optional_null_and_rejects_invalid_values() -> None:
    def handler(self, component: str | None = None) -> str | None:
        return component

    type_info = TypeInfo(parameters={"component": str | None})
    input_contract = callable_input_contract(handler, owner="Probe", method_name="recent")

    assert (
        normalize_private_payload(
            {},
            type_info=type_info,
            input_contract=input_contract,
        )
        == {}
    )
    assert normalize_private_payload(
        {"component": None},
        type_info=type_info,
        input_contract=input_contract,
    ) == {"component": None}
    assert normalize_private_payload(
        {"component": "api"},
        type_info=type_info,
        input_contract=input_contract,
    ) == {"component": "api"}

    with pytest.raises(ValidationError) as invalid:
        normalize_private_payload(
            {"component": ["api"]},
            type_info=type_info,
            input_contract=input_contract,
        )
    assert invalid.value.code == "request_validation_failed"


def test_normalize_private_payload_skips_coercion_for_valid_nullable_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(self, component: str | None = None) -> str | None:
        return component

    def fail_coercion(*_args, **_kwargs):
        raise AssertionError("valid nullable value reached typed coercion")

    monkeypatch.setattr(payload_module, "coerce_typed_value", fail_coercion)
    type_info = TypeInfo(parameters={"component": str | None})
    input_contract = callable_input_contract(handler, owner="Probe", method_name="recent")

    assert normalize_private_payload(
        {"component": None},
        type_info=type_info,
        input_contract=input_contract,
    ) == {"component": None}
    assert normalize_private_payload(
        {"component": "api"},
        type_info=type_info,
        input_contract=input_contract,
    ) == {"component": "api"}


def test_normalize_private_payload_skips_coercion_for_valid_mappings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(self, artifact: dict[str, Any], scores: dict[str, int]) -> None:
        return None

    def fail_coercion(*_args, **_kwargs):
        raise AssertionError("valid mapping reached typed coercion")

    monkeypatch.setattr(payload_module, "coerce_typed_value", fail_coercion)
    type_info = TypeInfo(parameters={"artifact": dict[str, Any], "scores": dict[str, int]})
    input_contract = callable_input_contract(handler, owner="Probe", method_name="store")
    artifact = {"items": [{"index": index} for index in range(1000)]}

    normalized = normalize_private_payload(
        {"artifact": artifact, "scores": {"a": 1}},
        type_info=type_info,
        input_contract=input_contract,
    )

    assert normalized["artifact"] is artifact
    assert normalized["scores"] == {"a": 1}


def test_normalize_private_payload_still_coerces_mismatched_mapping_values() -> None:
    def handler(self, scores: dict[str, int]) -> None:
        return None

    type_info = TypeInfo(parameters={"scores": dict[str, int]})
    input_contract = callable_input_contract(handler, owner="Probe", method_name="store")

    assert normalize_private_payload(
        {"scores": {"a": "1"}},
        type_info=type_info,
        input_contract=input_contract,
    ) == {"scores": {"a": 1}}
    with pytest.raises(ValidationError):
        normalize_private_payload(
            {"scores": {"a": "many"}},
            type_info=type_info,
            input_contract=input_contract,
        )


def test_typed_coercion_reuses_one_validator_per_annotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.runtime.serve.execution import coercion

    built: list[object] = []
    real_type_adapter = coercion.TypeAdapter

    def counting_type_adapter(annotation: object) -> object:
        built.append(annotation)
        return real_type_adapter(annotation)

    monkeypatch.setattr(coercion, "TypeAdapter", counting_type_adapter)
    coercion._type_adapter.cache_clear()

    assert coercion.coerce_typed_value(["1"], list[int] | None) == [1]
    assert coercion.coerce_typed_value(["2"], list[int] | None) == [2]

    assert built == [list[int] | None]


def test_normalize_private_payload_rejects_missing_and_unknown_parameters() -> None:
    def handler(self, component: str) -> str:
        return component

    type_info = TypeInfo(parameters={"component": str})
    input_contract = callable_input_contract(handler, owner="Probe", method_name="recent")

    with pytest.raises(ValidationError) as missing:
        normalize_private_payload(
            {},
            type_info=type_info,
            input_contract=input_contract,
        )
    assert missing.value.code == "missing_required_parameters"

    with pytest.raises(ValidationError) as unknown:
        normalize_private_payload(
            {"component": "api", "unexpected": True},
            type_info=type_info,
            input_contract=input_contract,
        )
    assert unknown.value.code == "unknown_private_parameters"


def test_normalize_payload_treats_callable_object_first_parameter_as_context() -> None:
    spec = _route_spec(parameters={"limit": int}, strict_query=True)

    class Handler:
        def __call__(self, endpoint_context, limit: int) -> int:
            return limit

    normalized = normalize_payload(
        {"limit": "5"},
        query_keys={"limit"},
        route_spec=spec,
        method_handler=Handler(),
    )

    assert normalized == {"limit": 5}

    with pytest.raises(ValidationError) as exc:
        normalize_payload(
            {},
            query_keys=set(),
            route_spec=spec,
            method_handler=Handler(),
        )

    assert exc.value.code == "missing_required_parameters"
    assert exc.value.details == {
        "errors": [{"code": "required", "message": "Field is required", "field": "limit"}]
    }


def test_normalize_payload_preserves_typed_upload_file_lists() -> None:
    spec = _route_spec(parameters={"files": list[UploadFile], "description": str})
    files = [
        UploadFile.from_bytes(b"a", filename="a.txt", content_type="text/plain"),
        UploadFile.from_bytes(b"b", filename="b.txt", content_type="text/plain"),
    ]

    normalized = normalize_payload(
        {"files": files, "description": "batch"},
        query_keys=set(),
        route_spec=spec,
        method_handler=lambda self, files, description="": None,
    )

    assert normalized["files"] is files
    assert normalized["description"] == "batch"


@pytest.mark.asyncio
async def test_policy_overrides_can_disable_required_auth() -> None:
    route = _route_spec(http_method="GET")
    route.options.policies = {"auth": {"enabled": True, "required": True}}
    engine = PolicyEngine.with_defaults(
        default_policies={"auth": {"enabled": True, "required": True}}
    )
    ctx = PolicyContext(
        route_spec=route,
        policy_overrides={"auth": {"enabled": False, "required": False}},
    )
    headers = await engine.run_before_async(ctx)
    assert headers == {}


@pytest.mark.asyncio
async def test_policy_overrides_can_require_auth() -> None:
    route = _route_spec(http_method="GET")
    route.options.policies = {"auth": {"enabled": False, "required": False}}
    engine = PolicyEngine.with_defaults(
        default_policies={"auth": {"enabled": False, "required": False}}
    )
    ctx = PolicyContext(
        route_spec=route,
        policy_overrides={"auth": {"enabled": True, "required": True}},
    )
    with pytest.raises(Exception):
        await engine.run_before_async(ctx)


def test_policy_overrides_merge_with_other_policies() -> None:
    route = _route_spec(http_method="GET")
    route.options.policies = {"validation": {"enabled": False}}
    engine = PolicyEngine.with_defaults(default_policies={"validation": {"enabled": True}})
    resolved = engine.resolved_policies(route, {"validation": {"enabled": False}})
    assert resolved["validation"]["enabled"] is False
