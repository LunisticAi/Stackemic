from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk.http import (
    HTTPTransportInput,
    build_http_execution_request,
)
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.execution.contracts import TransportInputError


def _route(*, method: str, path: str, parameters: dict[str, object]) -> RouteSpec:
    def handler(self, **kwargs):
        return kwargs

    return RouteSpec(
        id=f"Items:{method}:{path}",
        owner="Items",
        path=path,
        http_method=method,
        method_name="handle",
        handler=handler,
        type_info=TypeInfo(parameters=parameters),
        options=RouteOptions(),
    )


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(app_name="http-input-test")


def test_builder_preserves_repeated_query_values() -> None:
    route = _route(method="GET", path="/items", parameters={"tag": list[str]})

    request = build_http_execution_request(
        HTTPTransportInput(
            transport_request=object(),
            headers={},
            path_params={},
            query_items=(("tag", "one"), ("tag", "two")),
        ),
        route,
        _ctx(),
    )

    assert request.query_params == {"tag": ["one", "two"]}
    assert request.payload == {"tag": ["one", "two"]}


def test_builder_uses_case_insensitive_headers() -> None:
    route = _route(method="POST", path="/items", parameters={"value": int})

    request = build_http_execution_request(
        HTTPTransportInput(
            transport_request=object(),
            headers={"Content-Type": "application/json", "X-Request-ID": "request-1"},
            path_params={},
            query_items=(),
            body=b'{"value": 3}',
        ),
        route,
        _ctx(),
    )

    assert request.request_id == "request-1"
    assert request.payload == {"value": 3}


def test_unsupported_media_type_names_accepted_type() -> None:
    route = _route(method="POST", path="/items", parameters={"value": int})
    with pytest.raises(TransportInputError) as exc_info:
        build_http_execution_request(
            HTTPTransportInput(
                transport_request=object(),
                headers={"content-type": "text/plain"},
                path_params={},
                query_items=(),
                body=b"value=3",
            ),
            route,
            _ctx(),
        )
    assert exc_info.value.status == 415
    assert "application/json" in exc_info.value.message


def test_builder_rejects_body_for_bodyless_method() -> None:
    route = _route(method="GET", path="/items", parameters={})

    with pytest.raises(TransportInputError) as exc_info:
        build_http_execution_request(
            HTTPTransportInput(
                transport_request=object(),
                headers={"content-type": "application/json"},
                path_params={},
                query_items=(),
                body=b"{}",
            ),
            route,
            _ctx(),
        )

    assert (exc_info.value.status, exc_info.value.code) == (422, "body_not_allowed")


@pytest.mark.parametrize("field_code", ["ambiguous_request_inputs", "request_transport_mismatch"])
def test_builder_defers_source_validation_errors_to_the_executor(field_code: str) -> None:
    if field_code == "ambiguous_request_inputs":
        route = _route(method="GET", path="/items/{item_id}", parameters={"item_id": str})
        path_params = {"item_id": "path"}
        query_items = (("item_id", "query"),)
    else:
        route = _route(method="POST", path="/items", parameters={"value": int})
        path_params = {}
        query_items = (("value", "query"),)

    request = build_http_execution_request(
        HTTPTransportInput(
            transport_request=object(),
            headers={"content-type": "application/json"},
            path_params=path_params,
            query_items=query_items,
            body=b"",
        ),
        route,
        _ctx(),
    )

    # The executor reports the field errors only after identity admission.
    error = request.input_error
    assert error is not None
    assert request.payload == {}
    assert error.status == 422
    assert error.code == field_code
    if field_code == "ambiguous_request_inputs":
        assert error.details == {
            "errors": [
                {
                    "code": "ambiguous_field",
                    "message": "Field appears in multiple request sources",
                    "field": "item_id",
                }
            ]
        }
    else:
        assert error.details == {
            "errors": [
                {
                    "code": "wrong_location",
                    "message": "Expected field in body, not query",
                    "field": "value",
                }
            ]
        }
