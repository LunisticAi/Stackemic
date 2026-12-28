"""Integration tests for Stackemic end-to-end with Starlette."""

from __future__ import annotations

import pytest
from stackemic.tooling.testing.helpers import testing_database_for

pytest.importorskip("stackemic.adapters.starlette")

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
    from starlette.applications import Starlette

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import DELETE, GET, POST, BaseModel, Model, Stack, Stackemic

from ._helpers import make_public_app


def _stackemic(*args, **kwargs):
    return Stackemic(*args, **kwargs)


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicRouting:
    """Test Stackemic creates working Starlette routes."""

    def test_get_endpoint(self):
        class Item(Stack(BaseModel)):
            __tablename__ = "si_route_get"

            @GET("")
            def list(self):
                return [{"id": 1, "name": "item1"}]

        stack = make_public_app("test_get", stacks=[Item], prefix="/api")
        client = TestClient(stack.app)

        r = client.get("/api/si_route_get")
        assert r.status_code == 200
        assert r.json() == [{"id": 1, "name": "item1"}]

    def test_post_endpoint(self):
        class Item(Stack(BaseModel)):
            __tablename__ = "si_route_post"

            @POST("")
            def create(self, name: str):
                return {"name": name, "created": True}

        stack = make_public_app("test_post", stacks=[Item], prefix="/api")
        client = TestClient(stack.app)

        r = client.post("/api/si_route_post", json={"name": "widget"})
        assert r.status_code == 201
        assert r.json()["name"] == "widget"

    def test_delete_endpoint(self):
        class Item(Stack(BaseModel)):
            __tablename__ = "si_route_del"
            id: int

            @DELETE("{id}")
            def delete(self, id: int):
                return None

        stack = make_public_app("test_del", stacks=[Item], prefix="/api")
        client = TestClient(stack.app)

        r = client.delete("/api/si_route_del/42")
        assert r.status_code == 204

    def test_multiple_models(self):
        class User(Stack(BaseModel)):
            __tablename__ = "si_multi_user"

            @GET("")
            def list(self):
                return [{"name": "Alice"}]

        class Order(Stack(BaseModel)):
            __tablename__ = "si_multi_order"

            @GET("")
            def list(self):
                return [{"total": 100}]

        stack = make_public_app("test_multi", stacks=[User, Order], prefix="/api")
        client = TestClient(stack.app)

        r1 = client.get("/api/si_multi_user")
        assert r1.status_code == 200
        assert r1.json() == [{"name": "Alice"}]

        r2 = client.get("/api/si_multi_order")
        assert r2.status_code == 200
        assert r2.json() == [{"total": 100}]

    def test_config_accessible(self):
        class Widget(Stack(BaseModel)):
            __tablename__ = "si_config_widget"

            @GET("")
            def list(self):
                return []

        stack = _stackemic("test_config", stacks=[Widget], database=testing_database_for([Widget]))
        assert stack.config is not None
        assert len(stack.config.routes) > 0

    def test_routes_accessible(self):
        class Widget(Stack(BaseModel)):
            __tablename__ = "si_routes_widget"

            @GET("")
            def list(self):
                return []

        stack = _stackemic("test_routes", stacks=[Widget], database=testing_database_for([Widget]))
        assert isinstance(stack.routes, list)
        assert len(stack.routes) > 0

    def test_app_is_starlette(self):
        class Widget(Stack(BaseModel)):
            __tablename__ = "si_app_widget"

            @GET("")
            def list(self):
                return []

        stack = _stackemic("test_app", stacks=[Widget], database=testing_database_for([Widget]))
        assert isinstance(stack.app, Starlette)

    def test_instance_as_asgi_app(self):
        """Stackemic instance is directly usable as an ASGI app (e.g. uvicorn)."""

        class Widget(Stack(BaseModel)):
            __tablename__ = "si_asgi_widget"

            @GET("")
            def list(self):
                return [{"asgi": True}]

        stack = make_public_app("test_asgi", stacks=[Widget], prefix="/api")
        client = TestClient(stack)  # pass instance directly, not stack.app

        r = client.get("/api/si_asgi_widget")
        assert r.status_code == 200
        assert r.json() == [{"asgi": True}]


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicWithStackFactory:
    """Test using the Stack() factory with Stackemic."""

    def test_stack_class_in_models(self):
        class Product(Stack(BaseModel)):
            __tablename__ = "si_stack_product"

            @GET("")
            def list(self):
                return [{"id": 1}]

        stack = make_public_app("test_stack_cls", stacks=[Product], prefix="/api")
        client = TestClient(stack.app)

        r = client.get("/api/si_stack_product")
        assert r.status_code == 200
        assert r.json() == [{"id": 1}]

    def test_stack_as_table_primary_route(self):
        class Sessions(Stack(Model)):
            __tablename__ = "sessions_meta"
            __route__ = "sessions"

            @POST("")
            def create(self):
                return {"ok": True}

        stack = _stackemic(
            "test_stack_table",
            stacks=[Sessions],
            prefix="/api",
            database=testing_database_for([Sessions]),
        )
        paths = {r.path for r in stack.routes}
        assert "/api/sessions" in paths

    def test_subclass_adds_endpoints(self):
        class Product(Stack(BaseModel)):
            __tablename__ = "si_sub_product"

            @GET("")
            def list(self):
                return [{"id": 1}]

        class ProductAPI(Product):
            @POST("")
            def create(self, name: str):
                return {"name": name}

        # Pass the subclass — it contains both model and subclass endpoints
        stack = make_public_app("test_sub", stacks=[ProductAPI], prefix="/api")
        client = TestClient(stack.app)

        # Model endpoint routes
        r = client.get("/api/si_sub_product")
        assert r.status_code == 200
        assert r.json() == [{"id": 1}]

        # Subclass endpoint routes under primary model's route base
        r2 = client.post("/api/si_sub_product", json={"name": "widget"})
        assert r2.status_code == 201
        assert r2.json()["name"] == "widget"

    def test_subclass_named_route(self):
        class Task(Stack(BaseModel)):
            __tablename__ = "si_sub_task"

            @GET("")
            def list(self):
                return []

        class TaskAPI(Task):
            @GET("stats")
            def stats(self):
                return {"count": 42}

        stack = make_public_app("test_sub_named", stacks=[TaskAPI], prefix="/api")
        client = TestClient(stack.app)

        r = client.get("/api/si_sub_task/stats")
        assert r.status_code == 200
        assert r.json() == {"count": 42}


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicSetRouter:
    """Test set_router mounts on existing app."""

    def test_set_router(self):
        class Widget(Stack(BaseModel)):
            __tablename__ = "si_mount_widget"

            @GET("")
            def list(self):
                return [{"w": 1}]

        stack = make_public_app("test_mount", stacks=[Widget], prefix="/api")

        app = Starlette(routes=[])
        stack.set_router(app)

        client = TestClient(app)
        r = client.get("/api/si_mount_widget")
        assert r.status_code == 200
        assert r.json() == [{"w": 1}]


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicWithHooks:
    """Test Stackemic passes hooks through to pipeline."""

    def test_permission_hook_denies(self):
        from stackemic.errors import PermissionDeniedError

        def deny_all(spec, request, config):
            raise PermissionDeniedError("nope")

        class Secured(Stack(BaseModel)):
            __tablename__ = "si_hook_secured"

            @GET("", permissions=["admin"])
            def list(self):
                return []

        stack = _stackemic(
            "test_hooks",
            stacks=[Secured],
            prefix="/api",
            auth_policy=deny_all,
            database=testing_database_for([Secured]),
        )
        client = TestClient(stack.app)

        r = client.get("/api/si_hook_secured")
        assert r.status_code == 403

    def test_events_hook_called(self):
        events_log = []

        def log_events(phase, spec, data):
            events_log.append(phase)

        class Evented(Stack(BaseModel)):
            __tablename__ = "si_hook_evented"

            @GET("")
            def list(self):
                return []

        stack = make_public_app(
            "test_events",
            stacks=[Evented],
            prefix="/api",
            events_policy=log_events,
        )
        client = TestClient(stack.app)

        client.get("/api/si_hook_evented")
        assert "pre" in events_log
        assert "post" in events_log


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestAdapter:
    """Test custom adapter support."""

    def test_custom_adapter(self):
        class Widget(Stack(BaseModel)):
            __tablename__ = "si_adapter_widget"

            @GET("")
            def list(self):
                return [{"adapted": True}]

        stack = make_public_app(
            "test_adapter",
            stacks=[Widget],
        )
        client = TestClient(stack.app)

        r = client.get("/si_adapter_widget")
        assert r.status_code == 200
        assert r.json() == [{"adapted": True}]

    def test_adapter_protocol_check(self):
        from stackemic.adapters.sdk import Adapter
        from stackemic.adapters.starlette import StarletteAdapter

        adapter = StarletteAdapter()
        assert isinstance(adapter, Adapter)


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicErrorVisibility:
    """Test error logging and debug_errors traceback in response."""

    def test_500_without_debug_no_traceback(self):
        class Buggy(Stack(BaseModel)):
            __tablename__ = "si_err_no_debug"

            @GET("")
            def list(self):
                raise RuntimeError("boom")

        stack = make_public_app("test_err", stacks=[Buggy], debug_errors=False)
        client = TestClient(stack.app, raise_server_exceptions=False)

        r = client.get("/si_err_no_debug")
        assert r.status_code == 500
        body = r.json()
        assert "traceback" not in body.get("detail", {})

    def test_500_with_debug_includes_traceback(self):
        class Buggy(Stack(BaseModel)):
            __tablename__ = "si_err_debug"

            @GET("")
            def list(self):
                raise RuntimeError("boom")

        stack = make_public_app("test_err_debug", stacks=[Buggy], debug_errors=True)
        client = TestClient(stack.app, raise_server_exceptions=False)

        r = client.get("/si_err_debug")
        assert r.status_code == 500
        body = r.json()
        assert "traceback" in body["detail"]
        # Traceback should contain the original exception info
        tb_text = "\n".join(body["detail"]["traceback"])
        assert "RuntimeError" in tb_text
        assert "boom" in tb_text

    def test_500_logs_traceback(self, caplog):
        import logging

        class Buggy(Stack(BaseModel)):
            __tablename__ = "si_err_log"

            @GET("")
            def list(self):
                raise RuntimeError("log me")

        stack = make_public_app("test_err_log", stacks=[Buggy])
        client = TestClient(stack.app, raise_server_exceptions=False)

        with caplog.at_level(logging.ERROR, logger="stackemic.core.execution.pipeline"):
            r = client.get("/si_err_log")

        assert r.status_code == 500
        assert any("log me" in record.message for record in caplog.records)
        assert any(record.exc_info for record in caplog.records)


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestStackemicCORS:
    """Test strict CORS behavior."""

    def test_cors_disabled_by_default(self):
        class Item(Stack(BaseModel)):
            __tablename__ = "si_cors_default"

            @GET("")
            def list(self):
                return []

        stack = _stackemic("test_cors", stacks=[Item], database=testing_database_for([Item]))
        client = TestClient(stack.app)

        # Preflight request
        r = client.options(
            "/si_cors_default",
            headers={
                "Origin": "http://example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in r.headers

    def test_cors_disabled(self):
        class Item(Stack(BaseModel)):
            __tablename__ = "si_cors_off"

            @GET("")
            def list(self):
                return []

        stack = _stackemic(
            "test_no_cors", stacks=[Item], cors=False, database=testing_database_for([Item])
        )
        client = TestClient(stack.app)

        r = client.options(
            "/si_cors_off",
            headers={
                "Origin": "http://example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in r.headers

    def test_cors_custom_origins(self):
        class Item(Stack(BaseModel)):
            __tablename__ = "si_cors_custom"

            @GET("")
            def list(self):
                return []

        stack = _stackemic(
            "test_cors_custom",
            stacks=[Item],
            cors={"allow_origins": ["http://myapp.com"]},
            database=testing_database_for([Item]),
        )
        client = TestClient(stack.app)

        r = client.options(
            "/si_cors_custom",
            headers={
                "Origin": "http://myapp.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert r.headers.get("access-control-allow-origin") == "http://myapp.com"


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
class TestRequestIdContract:
    """Request ID propagation contract is X-Request-ID only."""

    def test_response_includes_x_request_id(self):
        class Ping(Stack(BaseModel)):
            __tablename__ = "si_reqid_generated"

            @GET("")
            def status(self):
                return {"ok": True}

        stack = make_public_app(
            "test_reqid_generated",
            stacks=[Ping],
            prefix="/api",
            request_logging=True,
        )
        client = TestClient(stack.app)

        response = client.get("/api/si_reqid_generated")
        assert response.status_code == 200
        request_id = response.headers.get("x-request-id")
        assert isinstance(request_id, str)
        assert request_id.strip() != ""

    def test_response_includes_x_request_id_by_default(self):
        class Ping(Stack(BaseModel)):
            __tablename__ = "si_reqid_default"

            @GET("")
            def status(self):
                return {"ok": True}

        stack = make_public_app(
            "test_reqid_default",
            stacks=[Ping],
            prefix="/api",
        )
        client = TestClient(stack.app)

        response = client.get("/api/si_reqid_default")
        assert response.status_code == 200
        request_id = response.headers.get("x-request-id")
        assert isinstance(request_id, str)
        assert request_id.strip() != ""

    def test_request_header_is_propagated_to_response(self):
        class Ping(Stack(BaseModel)):
            __tablename__ = "si_reqid_propagated"

            @GET("")
            def status(self):
                return {"ok": True}

        stack = make_public_app(
            "test_reqid_propagated",
            stacks=[Ping],
            prefix="/api",
            request_logging=True,
        )
        client = TestClient(stack.app)

        response = client.get(
            "/api/si_reqid_propagated",
            headers={"X-Request-ID": "req-12345"},
        )
        assert response.status_code == 200
        assert response.headers.get("x-request-id") == "req-12345"
