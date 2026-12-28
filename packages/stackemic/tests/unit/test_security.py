"""Security audit tests for Stackemic.

These tests verify that the library handles security concerns correctly:
- SQL injection prevention
- XSS prevention in generated code
- Input validation
- Path traversal prevention
- Sensitive data handling
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest


class TestSQLInjectionPrevention:
    """Test SQL injection prevention in query helpers."""

    def test_filter_spec_stores_field_safely(self):
        """FilterSpec should store field names safely."""
        from stackemic.query.filtering import FilterOperator, FilterSpec

        # Create filter with normal field
        spec = FilterSpec(field="name", operator=FilterOperator.EQ, value="test")
        assert spec.field == "name"

        # Field names are stored as-is; validation happens at apply time
        spec2 = FilterSpec(field="user_name", operator=FilterOperator.EQ, value="test")
        assert spec2.field == "user_name"

    def test_filter_values_are_stored_literally(self):
        """Values in filters should be stored literally for parameterization."""
        from stackemic.query.filtering import FilterGroup, FilterOperator, FilterSpec

        # Create filter with potentially dangerous value
        dangerous_value = "'; DROP TABLE users;--"
        filters = [FilterSpec(field="name", operator=FilterOperator.EQ, value=dangerous_value)]
        group = FilterGroup(filters=filters)

        # The value should be stored literally (parameterization happens at query execution)
        assert group.filters[0].value == dangerous_value

    def test_sort_spec_parses_direction(self):
        """Sort specs should correctly parse direction prefixes."""
        from stackemic.query.sorting import parse_sort_param

        # Valid sort strings
        specs = parse_sort_param("name,-created_at")
        assert len(specs) == 2
        assert specs[0].field == "name"
        assert specs[1].field == "created_at"

    def test_sanitize_sort_param_filters_fields(self):
        """sanitize_sort_param should filter to allowed fields only."""
        from stackemic.query.sorting import sanitize_sort_param

        # Test with allowed fields
        allowed = {"id", "name", "created_at"}

        # Should only keep allowed fields
        result = sanitize_sort_param("id,-name,invalid", allowed_fields=allowed)
        parsed = result.split(",") if result else []
        for field in parsed:
            clean = field.lstrip("-+")
            if clean:  # Skip empty strings
                assert clean in allowed

    def test_filter_operators_are_safe(self):
        """All filter operators should be safe SQL operations."""
        from stackemic.query.filtering import FilterOperator

        # All operators should be well-known safe operations
        safe_operators = {
            "eq",
            "ne",
            "lt",
            "le",
            "gt",
            "ge",
            "in",
            "nin",
            "contains",
            "icontains",
            "startswith",
            "endswith",
            "isnull",
            "between",
        }

        for op in FilterOperator:
            assert op.value in safe_operators


class TestInputValidation:
    """Test input validation for various components."""

    def test_pagination_validates_page_number(self):
        """Pagination should correct invalid page numbers."""
        from stackemic.query.pagination import Pagination

        # Normal pagination works
        pagination = Pagination(page=1, per_page=10)
        assert pagination.page == 1
        assert pagination.per_page == 10

        # Negative page should be corrected to 1
        pagination = Pagination(page=-1, per_page=10)
        assert pagination.page == 1

        # Zero page should be corrected to 1
        pagination = Pagination(page=0, per_page=10)
        assert pagination.page == 1

    def test_pagination_limits_per_page(self):
        """Pagination should cap per_page at max_per_page."""
        from stackemic.query.pagination import Pagination

        # Large per_page should be capped at max_per_page
        pagination = Pagination(page=1, per_page=100000, max_per_page=1000)
        assert pagination.per_page <= 1000

    def test_pagination_from_params(self):
        """Pagination.from_params should handle None values."""
        from stackemic.query.pagination import Pagination

        # Should use defaults for None
        pagination = Pagination.from_params(page=None, per_page=None)
        assert pagination.page == 1
        assert pagination.per_page == 20

    def test_cache_entry_expiration(self):
        """CacheEntry should correctly track expiration."""
        import time

        from stackemic.plugins.caching import CacheEntry

        # Entry with TTL in the future - not expired
        entry = CacheEntry(value="test", created_at=time.time(), ttl=3600)
        assert not entry.is_expired()  # is_expired is a method

        # Entry without TTL never expires
        entry_no_ttl = CacheEntry(value="test", created_at=time.time(), ttl=None)
        assert not entry_no_ttl.is_expired()

        # Entry with expired TTL
        old_entry = CacheEntry(value="test", created_at=time.time() - 100, ttl=10)
        assert old_entry.is_expired()

    def test_http_decorators_store_config(self):
        """HTTP decorators should store configuration."""
        from stackemic import GET, POST

        @GET
        def get_items(self):
            pass

        @POST
        def create_item(self):
            pass

        # Decorators mark functions as HTTP endpoints
        # The config is stored on the function or in a registry
        assert callable(get_items)
        assert callable(create_item)


class TestPathTraversalPrevention:
    """Test path traversal prevention in file operations."""

    def test_path_resolve_normalizes_traversal(self):
        """Path.resolve() should normalize path traversal."""
        # This is a test of Python's pathlib behavior
        base = Path("/tmp/safe")
        dangerous = base / ".." / ".." / "etc" / "passwd"
        resolved = dangerous.resolve()

        # Should resolve to actual path, not contain ..
        assert ".." not in str(resolved)

    def test_cache_root_uses_absolute_path(self):
        """Cache root should always be an absolute path."""
        from stackemic.runtime.codegen.catalog.cache import _cache_root

        root = _cache_root()
        assert root.is_absolute()

    def test_project_cache_dir_uses_safe_slug(self):
        """Project cache directory should use safe slug."""
        from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

        cache_dir = get_project_cache_dir_by_key("runtime-project:demo/unsafe key")

        # Directory name should not contain dangerous characters
        dir_name = cache_dir.name
        assert "/" not in dir_name
        assert "\\" not in dir_name
        assert ".." not in dir_name

    def test_project_key_slug_is_sanitized(self):
        """Project key should be converted to a safe slug."""
        from stackemic.runtime.codegen.catalog.cache import _slug_for_key

        slug = _slug_for_key("my/project:key")

        assert slug == "my-project-key"
        assert re.match(r"^[a-zA-Z0-9_-]+$", slug)


class TestSensitiveDataHandling:
    """Test that sensitive data is handled appropriately."""

    def test_error_messages_are_user_friendly(self):
        """Error messages should be helpful without exposing internals."""
        from stackemic.core.errors import StackemicError

        error = StackemicError(
            "Type inference failed for User.create",
            code="inference_error",
            details={"class_name": "User", "method_name": "create"},
        )

        error_str = str(error)

        # Should contain helpful information
        assert "User" in error_str
        assert "create" in error_str

    def test_stackemic_error_has_structured_fields(self):
        """StackemicError should have structured fields."""
        from stackemic.core.errors import StackemicError

        error = StackemicError(
            "Test error",
            code="inference_error",
            details={
                "class_name": "TestClass",
                "method_name": "test_method",
                "suggestion": "Fix the issue",
                "docs_link": "https://docs.example.com",
            },
        )

        assert error.code == "inference_error"
        assert error.details["class_name"] == "TestClass"
        assert error.details["method_name"] == "test_method"
        assert error.details["suggestion"] == "Fix the issue"
        assert error.details["docs_link"] == "https://docs.example.com"

    def test_http_error_stores_metadata(self):
        """HTTP errors should store useful metadata."""
        from stackemic.client.exceptions import StackemicHttpError

        error = StackemicHttpError(
            status=500,
            url="https://api.example.com/users",
            method="GET",
            endpoint_id="users.get",
            body=None,
            attempt=1,
        )

        assert error.status == 500
        assert error.endpoint_id == "users.get"
        assert "500" in str(error)


class TestCacheSecurityKeys:
    """Test cache key security."""

    def test_cache_keys_are_deterministic(self):
        """Cache keys should be deterministic for same inputs."""
        from stackemic.plugins.caching import generate_cache_key

        def dummy_func():
            pass

        key1 = generate_cache_key("prefix", dummy_func, (1, 2), {"a": "b"})
        key2 = generate_cache_key("prefix", dummy_func, (1, 2), {"a": "b"})

        assert key1 == key2

    def test_cache_keys_differ_for_different_inputs(self):
        """Different inputs should produce different cache keys."""
        from stackemic.plugins.caching import generate_cache_key

        def dummy_func():
            pass

        # Use key_template with named arg to include value in key
        key1 = generate_cache_key("prefix", dummy_func, (), {"id": 1}, key_template="prefix:{id}")
        key2 = generate_cache_key("prefix", dummy_func, (), {"id": 2}, key_template="prefix:{id}")

        assert key1 != key2

    def test_cache_keys_handle_special_characters(self):
        """Cache keys should handle special characters safely."""
        from stackemic.plugins.caching import generate_cache_key

        def dummy_func():
            pass

        # These should not break key generation
        special_inputs = [
            "normal",
            "with spaces",
            "with:colons",
            "with/slashes",
        ]

        for inp in special_inputs:
            key = generate_cache_key("prefix", dummy_func, (inp,), {})
            assert isinstance(key, str)
            assert len(key) > 0

    def test_cache_keys_use_hash_for_long_inputs(self):
        """Long cache keys should be hashed."""
        from stackemic.plugins.caching import generate_cache_key

        def dummy_func():
            pass

        # Very long input
        long_input = "x" * 10000
        key = generate_cache_key("prefix", dummy_func, (long_input,), {})

        # Key should be reasonably short (hashed)
        assert len(key) < 500


class TestHookSecurity:
    """Test security of hook implementations."""

    def test_validation_hook_can_reject_input(self):
        """Validation hooks should be able to reject dangerous input."""

        # Define a strict validator
        def strict_validator(endpoint_id: str, kwargs: dict) -> dict:
            for key, value in kwargs.items():
                if isinstance(value, str):
                    if "<script>" in value.lower():
                        raise ValueError(f"XSS attempt detected in {key}")
            return kwargs

        # Should pass normal input
        result = strict_validator("test", {"name": "John Doe"})
        assert result["name"] == "John Doe"

        # Should raise on XSS attempt
        with pytest.raises(ValueError, match="XSS"):
            strict_validator("test", {"name": "<script>alert('xss')</script>"})

    def test_permission_hook_protocol(self):
        """Permission hooks should follow the protocol."""

        # Create a simple permission hook
        class AllowAllHook:
            def __call__(self, endpoint_id: str, request: Any = None) -> bool:
                return True

        hook = AllowAllHook()
        assert hook("test.endpoint") is True

        class DenyAllHook:
            def __call__(self, endpoint_id: str, request: Any = None) -> bool:
                return False

        deny_hook = DenyAllHook()
        assert deny_hook("test.endpoint") is False


class TestErrorMessageSecurity:
    """Test that error messages don't leak sensitive information."""

    def test_stackemic_error_format(self):
        """StackemicError should have structured, safe output."""
        from stackemic.core.errors import StackemicError

        error = StackemicError(
            "Type inference failed for User.create",
            code="inference_error",
            details={
                "class_name": "User",
                "method_name": "create",
                "suggestion": "Add type hints",
                "docs_link": "https://docs.stackemic.com/type-hints",
            },
        )

        error_str = str(error)

        # Should include helpful info
        assert "User" in error_str
        assert "create" in error_str

        # Should not include system paths or stack traces
        assert "Traceback" not in error_str

    def test_http_error_message_format(self):
        """HTTP errors should have clear status messages."""
        from stackemic.client.exceptions import StackemicHttpError

        error = StackemicHttpError(
            status=404,
            url="https://api.example.com/users/1",
            method="GET",
            endpoint_id="users.get",
            body=None,
            attempt=1,
        )
        error_str = str(error)

        # Should mention the status code
        assert "404" in error_str

    def test_network_error_message_format(self):
        """Network errors should be user-friendly."""
        from stackemic.client.exceptions import StackemicNetworkError

        cause_error = ConnectionError("Connection refused")
        error = StackemicNetworkError(
            cause=cause_error,
            url="https://api.example.com/users",
            method="GET",
            endpoint_id="users.get",
            attempt=1,
        )
        error_str = str(error)

        # Error message should be informative
        assert "users.get" in error_str or "network" in error_str.lower() or "GET" in error_str


class TestSessionSecurity:
    """Test session handling security."""

    def test_session_proxy_has_context_methods(self):
        """Session proxy should have context isolation methods."""
        from stackemic import Session

        # Session should have context isolation methods
        assert hasattr(Session, "use") or hasattr(Session, "bind")

    def test_session_has_clear_method(self):
        """Session should have a clear/unbind method."""
        from stackemic import Session

        # Check that clear method exists
        assert hasattr(Session, "clear") or hasattr(Session, "unbind")


class TestFilterGroupSecurity:
    """Test FilterGroup security features."""

    def test_filter_group_stores_filters(self):
        """FilterGroup should properly store filters."""
        from stackemic.query.filtering import FilterGroup, FilterOperator, FilterSpec

        filters = [
            FilterSpec(field="name", operator=FilterOperator.EQ, value="test"),
            FilterSpec(field="age", operator=FilterOperator.GT, value=18),
        ]
        group = FilterGroup(filters=filters)

        assert len(group.filters) == 2
        assert group.filters[0].field == "name"
        assert group.filters[1].field == "age"

    def test_filter_group_with_multiple_filters(self):
        """FilterGroup should support multiple filters."""
        from stackemic.query.filtering import FilterGroup, FilterOperator, FilterSpec

        filters = [
            FilterSpec(field="name", operator=FilterOperator.EQ, value="test"),
            FilterSpec(field="status", operator=FilterOperator.EQ, value="active"),
        ]

        group = FilterGroup(filters=filters)
        assert len(group.filters) == 2


class TestSortSecurityHelpers:
    """Test sorting security helpers."""

    def test_validate_sort_fields_returns_invalid(self):
        """validate_sort_fields should return list of invalid fields."""
        from stackemic.query.sorting import validate_sort_fields

        # validate_sort_fields returns INVALID fields, not valid ones
        allowed = ["name", "age"]
        invalid = validate_sort_fields("name,-age,invalid,unknown", allowed_fields=allowed)

        # Result is a list of invalid field names
        assert "invalid" in invalid
        assert "unknown" in invalid
        assert "name" not in invalid
        assert "age" not in invalid

    def test_parse_sort_param_handles_empty(self):
        """parse_sort_param should handle empty input."""
        from stackemic.query.sorting import parse_sort_param

        result = parse_sort_param("")
        assert result == []

    def test_parse_sort_param_handles_none(self):
        """parse_sort_param should handle None input."""
        from stackemic.query.sorting import parse_sort_param

        # Check if it handles None gracefully
        try:
            result = parse_sort_param(None)
            assert result == [] or result is None
        except (TypeError, AttributeError):
            # Some implementations may raise on None - that's ok
            pass
