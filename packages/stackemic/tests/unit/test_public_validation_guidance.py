from __future__ import annotations

import pytest
from pydantic import BaseModel, field_validator
from pydantic_core import PydanticCustomError
from stackemic.adapters.sdk.errors import execution_error_result
from stackemic.core.contracts.config import RouteOptions, RouteSpec
from stackemic.core.errors import ErrorDetail, RateLimitError, ValidationError
from stackemic.runtime.serve.execution.coercion import coerce_typed_value
from stackemic.runtime.serve.execution.payload import normalize_payload


def _route() -> RouteSpec:
    return RouteSpec(
        id="User.create", owner="User", path="/users", http_method="POST", method_name="create"
    )


def test_explicit_field_errors_reach_public_response() -> None:
    error = ValidationError(
        "Invalid input",
        errors=[ErrorDetail("invalid_email", "Enter a valid email", field_name="email")],
    )
    result = execution_error_result(error, _route(), debug_errors=False)
    assert result.data["detail"]["details"]["errors"] == [
        {"code": "invalid_email", "message": "Enter a valid email", "field": "email"}
    ]


def test_typed_validation_never_echoes_submitted_input() -> None:
    try:
        coerce_typed_value("private-sample-value", int, field_name="password")
    except ValidationError as error:
        result = execution_error_result(error, _route(), debug_errors=False)
    else:
        raise AssertionError("invalid value accepted")
    assert "private-sample-value" not in str(result.data)
    assert result.data["detail"]["details"]["errors"] == [
        {
            "code": "int_parsing",
            "message": "Input should be a valid integer, unable to parse string as an integer",
            "field": "password",
        }
    ]


def test_missing_and_unknown_fields_share_field_error_shape() -> None:
    from stackemic.core.contracts.config import TypeInfo

    route = _route()
    route.options = RouteOptions(strict_body=True)
    route.type_info = TypeInfo(parameters={"email": str})
    for payload, expected_code, expected_field in (
        ({}, "missing_required_parameters", "email"),
        ({"email": "valid", "extra": 1}, "validation_failed", "extra"),
    ):
        try:
            normalize_payload(payload, set(), route, lambda self, email: email)
        except ValidationError as error:
            detail = execution_error_result(error, route, debug_errors=False).data["detail"]
        else:
            raise AssertionError("invalid request accepted")
        assert detail["code"] == expected_code
        assert detail["details"]["errors"][0]["field"] == expected_field


def test_custom_validator_message_does_not_echo_submitted_value() -> None:
    class SecretInput(BaseModel):
        password: str

        @field_validator("password")
        @classmethod
        def reject(cls, value: str) -> str:
            raise ValueError(f"Rejected private value: {value}")

    with pytest.raises(ValidationError) as raised:
        coerce_typed_value(
            {"password": "private-sample-value"}, SecretInput, field_name="credentials"
        )
    result = execution_error_result(raised.value, _route(), debug_errors=False)
    assert "private-sample-value" not in str(result.data)
    assert result.data["detail"]["details"]["errors"][0]["field"] == "credentials.password"


def test_custom_validator_cannot_spoof_builtin_code_to_expose_value() -> None:
    class SecretInput(BaseModel):
        password: str

        @field_validator("password")
        @classmethod
        def reject(cls, value: str) -> str:
            raise PydanticCustomError("string_type", "Private value: {secret}", {"secret": value})

    with pytest.raises(ValidationError) as raised:
        coerce_typed_value(
            {"password": "private-sample-value"}, SecretInput, field_name="credentials"
        )
    result = execution_error_result(raised.value, _route(), debug_errors=False)
    assert "private-sample-value" not in str(result.data)
    assert result.data["detail"]["details"]["errors"][0]["code"] == "string_type"


def test_validation_details_do_not_echo_nested_input() -> None:
    error = ValidationError(
        "Invalid input",
        details={
            "errors": [
                {"code": "bad", "input": {"secret": "private-sample-value"}, "message": "Invalid"}
            ]
        },
    )
    result = execution_error_result(error, _route(), debug_errors=False)
    assert "private-sample-value" not in str(result.data)
    assert result.data["detail"]["details"]["errors"] == [{"code": "bad", "message": "Invalid"}]


def test_rate_limit_exposes_retry_after_header() -> None:
    result = execution_error_result(RateLimitError(retry_after=60), _route(), debug_errors=False)
    assert result.headers["Retry-After"] == "60"
    assert result.status == 429


@pytest.mark.parametrize("value", [-1, True, 1.5])
def test_rate_limit_rejects_invalid_retry_after(value: object) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        RateLimitError(retry_after=value)
