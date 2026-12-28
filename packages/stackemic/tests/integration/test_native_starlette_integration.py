"""Tests for native Starlette integration.

Tests cover:
- Stackemic constructor with stacks= keyword argument
- CORS middleware configuration (disabled by default, explicit dict allowlist)
- Streaming session rebinding across async generator contexts
- __route__ vs __tablename__ preference for URL paths
- Metadata flattening for endpoint specs
"""

from __future__ import annotations

from typing import AsyncIterator

import pytest
from stackemic import STREAM

pytest.importorskip("stackemic.adapters.starlette")

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import GET, POST, BaseModel, Session, Stack

from ._helpers import make_public_app


def make_native_app(*model_classes, name="test", cors=False, prefix="/api"):
    """Create a native Starlette app using the current Stackemic DX.

    Uses the constructor-based API:
        instance = make_public_app(name, stacks=[...], cors=..., prefix=...)
        starlette_app = instance.app
    """
    instance = make_public_app(
        name,
        stacks=list(model_classes),
        prefix=prefix,
        cors=cors,
    )
    return instance.app, instance


# =============================================================================
# Stackemic Constructor Tests
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicFactoryCall:
    """Test Stackemic correctly handles model registration via constructor."""

    def test_constructor_with_models_builds_app(self):
        """make_public_app(name, stacks=[Model]) should eagerly build an ASGI app."""

        class TestModel(Stack(BaseModel)):
            __tablename__ = "test_factory_model"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        instance = make_public_app("test_factory", stacks=[TestModel])

        # .app should be a Starlette instance
        assert instance.app is not None
        # .routes should be populated
        assert isinstance(instance.routes, list)
        assert len(instance.routes) > 0


# =============================================================================
# CORS Middleware Tests
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestCORSMiddleware:
    """Test CORS middleware configuration via cors parameter."""

    def test_cors_true_is_rejected(self):
        """cors=True is invalid; CORS must be configured with explicit allow_origins."""

        class Health(Stack(BaseModel)):
            __tablename__ = "health_cors_true"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        with pytest.raises(TypeError, match="cors must be False/None or a dict"):
            make_native_app(Health, name="test_cors_true", cors=True)

    def test_cors_false_no_cors_headers(self):
        """cors=False should not add CORS middleware."""

        class Health(Stack(BaseModel)):
            __tablename__ = "health_cors_false"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        starlette_app, _ = make_native_app(Health, name="test_cors_false", cors=False)
        client = TestClient(starlette_app)

        # Regular request
        r = client.get(
            "/api/health_cors_false",
            headers={"Origin": "http://example.com"},
        )

        assert r.status_code == 200
        # Should NOT have CORS headers
        assert "access-control-allow-origin" not in r.headers

    def test_cors_list_is_rejected(self):
        """cors=list is invalid; CORS must be configured with explicit allow_origins."""

        class Health(Stack(BaseModel)):
            __tablename__ = "health_cors_list"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        with pytest.raises(TypeError, match="cors must be False/None or a dict"):
            make_native_app(
                Health,
                name="test_cors_list",
                cors=["http://localhost:3000", "http://example.com"],
            )

    def test_cors_credentials_default_disabled(self):
        """CORS allow_credentials defaults to false unless explicitly enabled."""

        class Health(Stack(BaseModel)):
            __tablename__ = "health_cors_creds"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        starlette_app, _ = make_native_app(
            Health,
            name="test_cors_creds",
            cors={"allow_origins": ["http://example.com"]},
        )
        client = TestClient(starlette_app)

        r = client.options(
            "/api/health_cors_creds",
            headers={
                "Origin": "http://example.com",
                "Access-Control-Request-Method": "GET",
            },
        )

        assert r.status_code == 200
        assert r.headers.get("access-control-allow-credentials") is None

    def test_cors_allows_configured_methods(self):
        """CORS should allow only configured HTTP methods."""

        class Health(Stack(BaseModel)):
            __tablename__ = "health_cors_methods"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        starlette_app, _ = make_native_app(
            Health,
            name="test_cors_methods",
            cors={
                "allow_origins": ["http://example.com"],
                "allow_methods": ["GET", "DELETE", "OPTIONS"],
            },
        )
        client = TestClient(starlette_app)

        r = client.options(
            "/api/health_cors_methods",
            headers={
                "Origin": "http://example.com",
                "Access-Control-Request-Method": "DELETE",
            },
        )

        assert r.status_code == 200
        allowed_methods = r.headers.get("access-control-allow-methods", "")
        assert "DELETE" in allowed_methods


# =============================================================================
# __route__ vs __tablename__ Tests
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestRouteVsTablename:
    """Test __route__ preference over __tablename__ for URL paths."""

    def test_route_attribute_used_for_url_path(self):
        """__route__ should be used for URL path when present."""

        class UserOperations(Stack(BaseModel)):
            __tablename__ = "user_operations_table"  # DB table name
            __route__ = "users"  # URL path should use this

            @GET("")
            def get(self) -> dict[str, list[object]]:
                return {"users": []}

        starlette_app, _ = make_native_app(UserOperations, name="test_route_attr", cors=False)
        client = TestClient(starlette_app)

        # Should be accessible at /api/users, NOT /api/user_operations_table
        r = client.get("/api/users")
        assert r.status_code == 200
        assert r.json() == {"users": []}

        # The tablename path should NOT work
        r2 = client.get("/api/user_operations_table")
        assert r2.status_code == 404

    def test_tablename_used_when_route_not_present(self):
        """__tablename__ should be used when __route__ is not present."""

        class Articles(Stack(BaseModel)):
            __tablename__ = "articles"
            # No __route__ attribute

            @GET("")
            def get(self) -> dict[str, list[object]]:
                return {"articles": []}

        starlette_app, _ = make_native_app(Articles, name="test_tablename_fallback", cors=False)
        client = TestClient(starlette_app)

        # Should be accessible at /api/articles (from __tablename__)
        r = client.get("/api/articles")
        assert r.status_code == 200
        assert r.json() == {"articles": []}

    def test_route_with_nested_path(self):
        """__route__ can specify nested paths like 'v1/users'."""

        class VersionedUsers(Stack(BaseModel)):
            __tablename__ = "versioned_users_db"
            __route__ = "v1/users"

            @GET("")
            def get(self) -> dict[str, object]:
                return {"version": "v1", "users": []}

        starlette_app, _ = make_native_app(VersionedUsers, name="test_nested_route", cors=False)
        client = TestClient(starlette_app)

        r = client.get("/api/v1/users")
        assert r.status_code == 200
        assert r.json()["version"] == "v1"


# =============================================================================
# Streaming Session Rebinding Tests
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStreamingSessionRebinding:
    """Test streaming endpoints properly rebind session in async generator context."""

    def test_streaming_endpoint_returns_sse(self):
        """Streaming endpoint should return Server-Sent Events."""

        class StreamTest(Stack(BaseModel)):
            __tablename__ = "stream_test"

            @STREAM
            @GET("stream")
            async def stream(self) -> AsyncIterator[dict[str, int]]:
                for i in range(3):
                    yield {"count": i}

        starlette_app, _ = make_native_app(StreamTest, name="test_streaming", cors=False)
        client = TestClient(starlette_app)

        with client.stream("GET", "/api/stream_test/stream") as r:
            assert r.status_code == 200
            assert "text/event-stream" in r.headers.get("content-type", "")

            # Collect streamed data
            chunks = list(r.iter_lines())
            # Should have data lines
            data_lines = [c for c in chunks if c.startswith("data:")]
            assert len(data_lines) >= 3

    def test_streaming_with_session_access(self):
        """Streaming endpoint should have access to session."""

        class StreamWithSession(Stack(BaseModel)):
            __tablename__ = "stream_with_session"

            @STREAM
            @GET("stream")
            async def stream(self) -> AsyncIterator[dict[str, bool]]:
                # Access session in generator
                session = Session.get()
                yield {"has_session": session is not None}
                yield {"done": True}

        starlette_app, _ = make_native_app(
            StreamWithSession, name="test_stream_session", cors=False
        )
        client = TestClient(starlette_app)

        with client.stream("GET", "/api/stream_with_session/stream") as r:
            assert r.status_code == 200
            chunks = list(r.iter_lines())
            # Should complete without session errors
            assert any("done" in c for c in chunks)

    def test_sse_passthrough_not_double_wrapped(self):
        """Pre-formatted SSE chunks should pass through without double-wrapping."""

        class SSEPassthrough(Stack(BaseModel)):
            __tablename__ = "sse_passthrough"

            @STREAM
            @GET("stream")
            async def stream(self) -> AsyncIterator[str]:
                # Yield pre-formatted SSE chunks (like Demo does)
                yield "event: workflow.start\n"
                yield "data: {}\n\n"
                yield "event: message\n"
                yield 'data: {"text": "hello"}\n\n'
                yield "event: workflow.end\n"
                yield "data: {}\n\n"

        starlette_app, _ = make_native_app(SSEPassthrough, name="test_sse_passthrough", cors=False)
        client = TestClient(starlette_app)

        with client.stream("GET", "/api/sse_passthrough/stream") as r:
            assert r.status_code == 200
            chunks = list(r.iter_lines())

            # Should have event: lines NOT wrapped in data:
            event_lines = [c for c in chunks if c.startswith("event:")]
            assert len(event_lines) >= 3, f"Expected event lines, got: {chunks}"

            # Should NOT have "data: event:" (double-wrapped)
            double_wrapped = [c for c in chunks if c.startswith("data: event:")]
            assert len(double_wrapped) == 0, f"Found double-wrapped: {double_wrapped}"


# =============================================================================
# Metadata Flattening Tests
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestMetadataFlattening:
    """Test metadata dict is properly flattened for endpoint specs."""

    def test_stream_flag_in_metadata_works(self):
        """stream=True in decorator metadata should be detected."""

        class MetaStreamTest(Stack(BaseModel)):
            __tablename__ = "meta_stream_test"

            # stream=True goes into metadata dict
            @STREAM
            @GET("events")
            async def events(self) -> AsyncIterator[dict[str, str]]:
                yield {"event": "start"}
                yield {"event": "end"}

        starlette_app, _ = make_native_app(MetaStreamTest, name="test_meta_stream", cors=False)
        client = TestClient(starlette_app)

        with client.stream("GET", "/api/meta_stream_test/events") as r:
            assert r.status_code == 200
            # Should be SSE content type (streaming detected from metadata)
            assert "text/event-stream" in r.headers.get("content-type", "")


# =============================================================================
# App State and Middleware Tests
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestAppStateAndMiddleware:
    """Test app.state access and add_middleware functionality."""

    def test_app_state_accessible(self):
        """Starlette app.state should be accessible for storing custom data."""

        class Health(Stack(BaseModel)):
            __tablename__ = "health_state_test"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        starlette_app, _ = make_native_app(Health, name="test_state", cors=False)

        # Should be able to set state on the Starlette app
        starlette_app.state.custom_value = "test123"
        assert starlette_app.state.custom_value == "test123"

    def test_add_middleware_works(self):
        """add_middleware should add middleware to the app."""

        class MiddlewareTest(Stack(BaseModel)):
            __tablename__ = "middleware_test"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"status": "ok"}

        starlette_app, _ = make_native_app(MiddlewareTest, name="test_middleware", cors=False)

        # Add a simple middleware via the helper
        from starlette.middleware.gzip import GZipMiddleware

        starlette_app.add_middleware(GZipMiddleware, minimum_size=500)

        client = TestClient(starlette_app)
        r = client.get("/api/middleware_test")
        assert r.status_code == 200


# =============================================================================
# Integration Tests - Full Request Cycle
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestFullRequestCycle:
    """Test complete request cycles through native Starlette integration."""

    def test_get_request_cycle(self):
        """Complete GET request should work through native integration."""

        class Items(Stack(BaseModel)):
            __tablename__ = "items_cycle"
            id: int

            @GET("")
            def list_items(self) -> dict[str, list[str]]:
                return {"items": ["a", "b", "c"]}

            @GET("{id}")
            def get_item(self, id) -> dict[str, object]:
                return {"id": id, "name": f"Item {id}"}

        starlette_app, _ = make_native_app(
            Items,
            name="test_get_cycle",
            cors={"allow_origins": ["http://example.com"]},
        )
        client = TestClient(starlette_app)

        # List items
        r = client.get("/api/items_cycle")
        assert r.status_code == 200
        assert r.json()["items"] == ["a", "b", "c"]

        # Get single item
        r2 = client.get("/api/items_cycle/123")
        assert r2.status_code == 200
        assert r2.json()["id"] == 123

    def test_post_request_cycle(self):
        """Complete POST request should work through native integration."""

        class Items(Stack(BaseModel)):
            __tablename__ = "items_post_cycle"

            @POST("")
            def create_item(self, name: str) -> dict[str, object]:
                return {"created": True, "name": name}

        starlette_app, _ = make_native_app(
            Items,
            name="test_post_cycle",
            cors={"allow_origins": ["http://example.com"]},
        )
        client = TestClient(starlette_app)

        r = client.post("/api/items_post_cycle", json={"name": "NewItem"})
        assert r.status_code == 201
        assert r.json()["created"] is True
        assert r.json()["name"] == "NewItem"

    def test_query_payload_type_coercion_in_native_integration(self):
        class QueryTyped(Stack(BaseModel)):
            __tablename__ = "query_typed_cycle"

            @GET("coerce")
            def coerce(self, count: int, enabled: bool) -> dict[str, object]:
                return {"count": count, "enabled": enabled}

        starlette_app, _ = make_native_app(
            QueryTyped, name="test_query_payload_type_coercion", cors=False
        )
        client = TestClient(starlette_app)
        r = client.get("/api/query_typed_cycle/coerce?count=7&enabled=true")
        assert r.status_code == 200
        assert r.json() == {"count": 7, "enabled": True}

    def test_json_payload_type_coercion_in_native_integration(self):
        class BodyTyped(Stack(BaseModel)):
            __tablename__ = "body_typed_cycle"

            @POST("coerce")
            def coerce(self, count: int, ratio: float) -> dict[str, object]:
                return {"count": count, "ratio": ratio}

        starlette_app, _ = make_native_app(
            BodyTyped, name="test_json_payload_type_coercion", cors=False
        )
        client = TestClient(starlette_app)
        r = client.post(
            "/api/body_typed_cycle/coerce",
            json={"count": "9", "ratio": "2.5"},
        )
        assert r.status_code == 201
        assert r.json() == {"count": 9, "ratio": 2.5}

    def test_cors_with_full_request(self):
        """CORS headers should be present on actual requests."""

        class CORSItems(Stack(BaseModel)):
            __tablename__ = "cors_items_full"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"cors": "enabled"}

        starlette_app, _ = make_native_app(
            CORSItems,
            name="test_cors_full",
            cors={"allow_origins": ["http://example.com"]},
        )
        client = TestClient(starlette_app)

        r = client.get(
            "/api/cors_items_full",
            headers={"Origin": "http://example.com"},
        )

        assert r.status_code == 200
        assert "access-control-allow-origin" in r.headers

    def test_error_handling_in_native_integration(self):
        """Errors should be properly handled and returned as JSON."""

        class ErrorTest(Stack(BaseModel)):
            __tablename__ = "error_test"

            @GET("fail")
            def fail(self) -> dict[str, object]:
                raise ValueError("Intentional error")

        starlette_app, _ = make_native_app(ErrorTest, name="test_errors", cors=False)
        client = TestClient(starlette_app, raise_server_exceptions=False)

        r = client.get("/api/error_test/fail")
        # Should return error response, not crash
        assert r.status_code >= 400


# =============================================================================
# Edge Cases
# =============================================================================


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_empty_response(self):
        """Empty response should be handled correctly."""

        class EmptyTest(Stack(BaseModel)):
            __tablename__ = "empty_test"

            @GET("")
            def get(self) -> dict[str, object]:
                return {}

        starlette_app, _ = make_native_app(EmptyTest, name="test_empty", cors=False)
        client = TestClient(starlette_app)

        r = client.get("/api/empty_test")
        assert r.status_code == 200
        assert r.json() == {}

    def test_none_response(self):
        """None response should be handled correctly."""

        class NoneTest(Stack(BaseModel)):
            __tablename__ = "none_test"

            @GET("")
            def get(self) -> None:
                return None

        starlette_app, _ = make_native_app(NoneTest, name="test_none", cors=False)
        client = TestClient(starlette_app)

        r = client.get("/api/none_test")
        assert r.status_code == 200

    def test_multiple_models_same_app(self):
        """Multiple models should coexist in the same app."""

        class Users(Stack(BaseModel)):
            __tablename__ = "users_multi"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"type": "users"}

        class Products(Stack(BaseModel)):
            __tablename__ = "products_multi"

            @GET("")
            def get(self) -> dict[str, str]:
                return {"type": "products"}

        starlette_app, _ = make_native_app(Users, Products, name="test_multi", cors=False)
        client = TestClient(starlette_app)

        r1 = client.get("/api/users_multi")
        assert r1.status_code == 200
        assert r1.json()["type"] == "users"

        r2 = client.get("/api/products_multi")
        assert r2.status_code == 200
        assert r2.json()["type"] == "products"

    def test_special_characters_in_path_param(self):
        """Path parameters with special chars should be handled."""

        class SpecialTest(Stack(BaseModel)):
            __tablename__ = "special_test"

            @GET("{slug}")
            def get(self, slug: str) -> dict[str, str]:
                return {"slug": slug}

        starlette_app, _ = make_native_app(SpecialTest, name="test_special", cors=False)
        client = TestClient(starlette_app)

        # URL encoded special chars
        r = client.get("/api/special_test/hello%20world")
        assert r.status_code == 200
        assert r.json()["slug"] == "hello world"
