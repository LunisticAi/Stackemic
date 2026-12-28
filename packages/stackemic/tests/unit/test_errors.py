"""Tests for core error types."""

import pytest
from stackemic.core.errors import (
    ConflictError,
    ErrorDetail,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    StackemicError,
    ValidationError,
)


class TestErrorDetail:
    def test_basic_creation(self):
        detail = ErrorDetail(code="test_error", message="Test message")
        assert detail.code == "test_error"
        assert detail.message == "Test message"
        assert detail.field_name is None
        assert detail.details == {}

    def test_with_field(self):
        detail = ErrorDetail(code="invalid_field", message="Invalid value", field_name="email")
        assert detail.field_name == "email"

    def test_to_dict(self):
        detail = ErrorDetail(
            code="test",
            message="msg",
            field_name="name",
            details={"min": 1, "max": 100},
        )
        d = detail.to_dict()
        assert d["code"] == "test"
        assert d["message"] == "msg"
        assert d["field"] == "name"
        assert d["details"] == {"min": 1, "max": 100}

    def test_to_dict_minimal(self):
        detail = ErrorDetail(code="test", message="msg")
        d = detail.to_dict()
        assert "field" not in d
        assert "details" not in d


class TestStackemicError:
    def test_default_status(self):
        err = StackemicError("Something went wrong")
        assert err.status == 500
        assert err.code == "stackemic_error"
        assert str(err) == "Something went wrong"

    def test_custom_status(self):
        err = StackemicError("Custom", status=418, code="teapot")
        assert err.status == 418
        assert err.code == "teapot"

    def test_with_details(self):
        err = StackemicError("Error", details={"key": "value"})
        assert err.details == {"key": "value"}

    def test_to_dict(self):
        err = StackemicError("Test error", status=500, details={"info": "data"})
        d = err.to_dict()
        assert d["code"] == "stackemic_error"
        assert d["message"] == "Test error"
        assert d["status"] == 500
        assert d["details"] == {"info": "data"}

    def test_is_exception(self):
        with pytest.raises(StackemicError) as exc_info:
            raise StackemicError("Test")
        assert str(exc_info.value) == "Test"


class TestNotFoundError:
    def test_defaults(self):
        err = NotFoundError("User not found")
        assert err.status == 404
        assert err.code == "not_found"
        assert str(err) == "User not found"


class TestConflictError:
    def test_defaults(self):
        err = ConflictError("Already exists")
        assert err.status == 409
        assert err.code == "conflict"


class TestRateLimitError:
    def test_defaults(self):
        err = RateLimitError()
        assert err.status == 429
        assert err.code == "rate_limited"
        assert str(err) == "Rate limit exceeded"

    def test_with_retry_after(self):
        err = RateLimitError(retry_after=60)
        assert err.retry_after == 60


class TestValidationError:
    def test_defaults(self):
        err = ValidationError()
        assert err.status == 422
        assert err.code == "validation_failed"
        assert err.errors == []

    def test_with_errors(self):
        errors = [
            ErrorDetail(code="required", message="Field required", field_name="name"),
            ErrorDetail(code="invalid", message="Invalid email", field_name="email"),
        ]
        err = ValidationError("Invalid input", errors=errors)
        assert len(err.errors) == 2
        assert err.errors[0].field_name == "name"

    def test_is_value_error(self):
        err = ValidationError()
        assert isinstance(err, ValueError)


class TestPermissionDeniedError:
    def test_defaults(self):
        err = PermissionDeniedError("Access denied")
        assert err.status == 403
        assert err.code == "permission_denied"

    def test_is_permission_error(self):
        err = PermissionDeniedError()
        assert isinstance(err, PermissionError)
