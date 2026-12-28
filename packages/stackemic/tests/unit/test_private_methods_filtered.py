"""Test that private methods (starting with _) are not exposed as HTTP endpoints.

Private methods are internal helpers and should not be exposed via HTTP routes,
even if they have HTTP decorators applied.
"""

from __future__ import annotations

from stackemic import GET, POST, BaseModel, Stack


class TestPrivateMethodsFiltered:
    """Tests for private method filtering in HTTP endpoint registration."""

    def test_private_methods_not_in_http_methods(self):
        """Methods starting with _ should not appear in get_http_methods()."""

        class Resource(Stack(BaseModel)):
            __tablename__ = "resource"

            @GET("public")
            def public_endpoint(self):
                return {"public": True}

            @GET("_private")
            def _private_helper(self):
                """This should NOT be exposed as an endpoint."""
                return {"private": True}

            @POST("_internal")
            def _internal_operation(self):
                """This should NOT be exposed either."""
                return {"internal": True}

        http_methods = Resource.get_http_methods()

        # Public method should be registered
        assert "public_endpoint" in http_methods

        # Private methods should NOT be registered
        assert "_private_helper" not in http_methods
        assert "_internal_operation" not in http_methods

    def test_private_methods_not_in_config(self):
        """Private methods should not appear in get_config()['http_methods']."""

        class API(Stack(BaseModel)):
            __tablename__ = "api"

            @GET("")
            def get(self):
                return {"ok": True}

            @GET("_validate")
            def _validate_input(self):
                """Internal validation helper."""
                return False

        http_methods = {route.method_name for route in API.get_config().routes}

        # Public method should be in config
        assert "get" in http_methods

        # Private method should NOT be in config
        assert "_validate_input" not in http_methods

    def test_double_underscore_methods_also_filtered(self):
        """Methods with __ prefix should also be filtered."""

        class Model(Stack(BaseModel)):
            __tablename__ = "model"

            @GET("visible")
            def visible(self):
                return {}

            @GET("__hidden")
            def __hidden_method(self):
                """Dunder-prefixed method."""
                return {}

        http_methods = Model.get_http_methods()

        assert "visible" in http_methods
        assert "__hidden_method" not in http_methods

    def test_private_method_can_still_be_called_internally(self):
        """Private methods should still work when called directly in code."""

        class Service(Stack(BaseModel)):
            __tablename__ = "service"

            @GET("compute")
            def compute(self, value: int):
                # Use private helper internally
                return {"result": Service._helper(value)}

            @staticmethod
            def _helper(x: int) -> int:
                """Private helper that can be used internally."""
                return x * 2

        # Private helper works when called directly
        assert Service._helper(5) == 10

        # But it's not exposed as HTTP endpoint
        http_methods = Service.get_http_methods()
        assert "_helper" not in http_methods
        assert "compute" in http_methods

    def test_mixed_public_private_methods(self):
        """Verify correct filtering with a mix of public and private methods."""

        class MixedAPI(Stack(BaseModel)):
            __tablename__ = "pm_mixed"

            @GET("list")
            def list_items(self):
                return []

            @POST("create")
            def create_item(self):
                return {"id": 1}

            @GET("_cache_key")
            def _get_cache_key(self):
                return "key"

            @POST("_log")
            def _log_operation(self):
                pass

            @GET("search")
            def search(self):
                return []

        http_methods = MixedAPI.get_http_methods()

        # All public methods should be present
        assert "list_items" in http_methods
        assert "create_item" in http_methods
        assert "search" in http_methods

        # No private methods should be present
        assert "_get_cache_key" not in http_methods
        assert "_log_operation" not in http_methods

        # Verify count
        assert len(http_methods) == 3
