from __future__ import annotations

from typing import Any

import pytest
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.errors import ValidationError
from stackemic.runtime.serve.execution.payload import normalize_payload


def _handler_without_kwargs(self: Any, name: str) -> str:
    return name


def _handler_with_kwargs(self: Any, name: str, **kwargs: Any) -> dict[str, Any]:
    return {"name": name, **kwargs}


def _route_spec(*, strict_body: bool, strict_query: bool = False) -> RouteSpec:
    return RouteSpec(
        id="Strict:POST:/strict",
        owner="Strict",
        path="/strict",
        http_method="POST",
        method_name="create",
        type_info=TypeInfo(parameters={"name": str}),
        options=RouteOptions(
            strict_body=strict_body,
            strict_query=strict_query,
        ),
    )


@pytest.mark.parametrize(
    "handler",
    [_handler_without_kwargs, _handler_with_kwargs],
)
def test_strict_body_rejects_unknown_field_before_normalization_drops_it(
    handler: Any,
) -> None:
    with pytest.raises(ValidationError, match="Unknown body fields") as exc:
        normalize_payload(
            {"name": "kept", "unexpected": "must-not-be-dropped"},
            query_keys=set(),
            route_spec=_route_spec(strict_body=True),
            method_handler=handler,
        )

    assert exc.value.details["errors"] == [
        {"code": "unknown_field", "message": "Field is not accepted in body", "field": "unexpected"}
    ]


def test_non_strict_body_preserves_existing_unknown_field_filtering() -> None:
    normalized = normalize_payload(
        {"name": "kept", "unexpected": "dropped"},
        query_keys=set(),
        route_spec=_route_spec(strict_body=False),
        method_handler=_handler_without_kwargs,
    )

    assert normalized == {"name": "kept"}


def test_non_strict_body_preserves_unknown_fields_for_kwargs_handler() -> None:
    normalized = normalize_payload(
        {"name": "kept", "extension": "preserved"},
        query_keys=set(),
        route_spec=_route_spec(strict_body=False),
        method_handler=_handler_with_kwargs,
    )

    assert normalized == {"name": "kept", "extension": "preserved"}


def test_unknown_query_field_is_not_misclassified_as_body_input() -> None:
    normalized = normalize_payload(
        {"name": "kept", "optional_query": "dropped"},
        query_keys={"optional_query"},
        route_spec=_route_spec(strict_body=True, strict_query=False),
        method_handler=_handler_without_kwargs,
    )

    assert normalized == {"name": "kept"}


def test_strict_query_still_rejects_unknown_query_field() -> None:
    with pytest.raises(ValidationError, match="Unknown query parameters") as exc:
        normalize_payload(
            {"name": "kept", "unexpected_query": "rejected"},
            query_keys={"unexpected_query"},
            route_spec=_route_spec(strict_body=True, strict_query=True),
            method_handler=_handler_without_kwargs,
        )

    assert exc.value.details["errors"] == [
        {
            "code": "unknown_field",
            "message": "Parameter is not accepted in query",
            "field": "unexpected_query",
        }
    ]
