"""Public endpoint exception names and import boundary."""

import importlib

import pytest
import stackemic


@pytest.mark.parametrize(
    ("name", "status", "code"),
    [
        ("NotFoundError", 404, "not_found"),
        ("ConflictError", 409, "conflict"),
        ("PermissionDeniedError", 403, "permission_denied"),
        ("RateLimitError", 429, "rate_limited"),
        ("RequestTimeoutError", 503, "request_timeout"),
        ("ConcurrencyLimitError", 503, "concurrency_limit_exceeded"),
        ("DatabaseBusyError", 503, "database_busy"),
        ("ValidationError", 422, "validation_failed"),
    ],
)
def test_public_endpoint_errors_have_consistent_names(name: str, status: int, code: str) -> None:
    errors = importlib.import_module("stackemic.errors")
    cls = getattr(errors, name)
    error = cls() if name == "DatabaseBusyError" else cls("invalid input")
    assert isinstance(error, errors.StackemicError)
    assert (error.status, error.code) == (status, code)
    assert name in errors.__all__
    assert not hasattr(stackemic, name)
    assert name not in stackemic.__all__


def test_old_endpoint_names_and_flat_exports_are_absent() -> None:
    errors = importlib.import_module("stackemic.errors")
    for old in (
        "ValidationFailed",
        "PermissionDenied",
        "RateLimitExceeded",
        "ConcurrencyLimitExceeded",
    ):
        assert not hasattr(errors, old)
        assert not hasattr(stackemic, old)
    assert not hasattr(stackemic, "StackemicError")
    assert not hasattr(stackemic, "ErrorDetail")
    assert errors.StackemicError("bad", status=422, code="bad").to_dict() == {
        "code": "bad",
        "message": "bad",
        "status": 422,
    }
    assert errors.ErrorDetail("bad", "bad").to_dict() == {"code": "bad", "message": "bad"}


@pytest.mark.parametrize(
    "name", ["RequestTimeoutError", "ConcurrencyLimitError", "DatabaseBusyError"]
)
def test_retryable_unavailable_errors_are_safe_to_expose(name: str) -> None:
    errors = importlib.import_module("stackemic.errors")
    cls = getattr(errors, name)
    error = cls() if name == "DatabaseBusyError" else cls("deadline passed")
    assert error.status == 503
    assert error.safe_to_expose is True
