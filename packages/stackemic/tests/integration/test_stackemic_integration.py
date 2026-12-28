"""Integration tests for Stackemic standalone application.

Tests cover:
- Full request/response lifecycle with TestClient
- Model endpoints (GET)
- Route generation and prefix handling
- Middleware execution via Starlette app
- Lifecycle hooks via Starlette app
- ASGI interface
- ConfigGraph integration
"""

import pytest

# Skip all tests if starlette not installed
pytest.importorskip("starlette")

from sqlalchemy import inspect, text
from stackemic import GET, Model, SchemaValidationError, Session, Stack
from stackemic.core.contracts.config import ConfigGraph
from stackemic.databases import SQLite
from stackemic.tooling.testing import write_initial_revision
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app

# ---------------------------------------------------------------------------
# Model endpoint tests
# Each test defines uniquely-named model classes so dynamic SQLAlchemy mappings
# and table names stay isolated across the integration suite.
# ---------------------------------------------------------------------------


class TestModelEndpoints:
    """Tests for mounted model endpoints."""

    def test_model_list_endpoint(self):
        """Test model GET list endpoint returns 200 with empty list."""

        class ListItem(Model):
            __tablename__ = "items_list_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        app = make_public_app("test", stacks=[Stack(ListItem)])
        client = TestClient(app.app)

        response = client.get("/items_list_test")
        assert response.status_code == 200
        assert response.json() == []

    def test_model_with_prefix(self):
        """Test model routes respect the prefix parameter."""

        class PrefixWidget(Model):
            __tablename__ = "widgets_prefix_test"
            id: int
            name: str

            @GET("")
            def list_widgets(self) -> list[object]:
                return []

        app = make_public_app("test", stacks=[Stack(PrefixWidget)], prefix="/v2")
        client = TestClient(app.app)

        response = client.get("/v2/widgets_prefix_test")
        assert response.status_code == 200
        assert response.json() == []


# ---------------------------------------------------------------------------
# Middleware tests (via the underlying Starlette .app)
# ---------------------------------------------------------------------------


class TestStackemicMiddleware:
    """Tests for middleware execution via the Starlette app."""

    def test_middleware_executes(self):
        """Test that ASGI middleware wrapping .app is executed on requests."""
        executed = []

        class TrackingMiddleware:
            def __init__(self, inner_app):
                self.inner_app = inner_app

            async def __call__(self, scope, receive, send):
                executed.append("before")
                await self.inner_app(scope, receive, send)
                executed.append("after")

        class MWItem(Model):
            __tablename__ = "items_mw_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(MWItem)])

        # Wrap the Starlette app with middleware via Starlette's own API
        instance.app.add_middleware(TrackingMiddleware)
        client = TestClient(instance.app)

        response = client.get("/items_mw_test")
        assert response.status_code == 200
        assert "before" in executed
        assert "after" in executed


# ---------------------------------------------------------------------------
# ASGI interface tests
# ---------------------------------------------------------------------------


class TestStackemicASGI:
    """Tests for ASGI interface."""

    def test_stackemic_is_asgi_callable(self):
        """Test that Stackemic instance can be used directly as ASGI app."""

        class ASGIItem(Model):
            __tablename__ = "items_asgi_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(ASGIItem)])

        # Stackemic implements __call__ so it works as an ASGI app
        client = TestClient(instance)
        response = client.get("/items_asgi_test")
        assert response.status_code == 200
        assert response.json() == []


# ---------------------------------------------------------------------------
# Route and config tests
# ---------------------------------------------------------------------------


class TestStackemicRoutesPaths:
    """Tests for route path generation."""

    def test_routes_property_returns_list(self):
        """Test .routes is a list with at least one route."""

        class RoutesItem(Model):
            __tablename__ = "items_routes_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(RoutesItem)])

        routes = instance.routes
        assert isinstance(routes, list)
        assert len(routes) >= 1

    def test_config_property_is_config_graph(self):
        """Test .config is a ConfigGraph with model and route specs."""

        class ConfigItem(Model):
            __tablename__ = "items_config_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(ConfigItem)])

        assert isinstance(instance.config, ConfigGraph)
        # ConfigGraph should contain at least the model we registered
        assert len(instance.config.models) >= 1
        # ConfigGraph should contain at least one route
        assert len(instance.config.routes) >= 1

    def test_app_property_is_starlette(self):
        """Test .app is a Starlette application."""
        from starlette.applications import Starlette

        class AppItem(Model):
            __tablename__ = "items_app_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(AppItem)])

        assert isinstance(instance.app, Starlette)


# ---------------------------------------------------------------------------
# Constructor validation tests
# ---------------------------------------------------------------------------


class TestStackemicConstructor:
    """Tests for constructor validation."""

    def test_requires_at_least_one_stack(self):
        """Test that Stackemic raises ValueError with no stacks."""
        with pytest.raises(ValueError, match="at least one stack"):
            make_public_app("test", stacks=[])

    def test_name_stored(self):
        """Test that the name parameter is stored on the instance."""

        class NameItem(Model):
            __tablename__ = "items_name_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("my-api", stacks=[Stack(NameItem)])
        assert instance.name == "my-api"


class TestRuntimeSchemaBootstrap:
    def test_default_managed_sqlite_startup_fails_closed_without_creating_database(
        self,
        tmp_path,
    ):
        class BootstrapItem(Model):
            __tablename__ = "bootstrap_items_startup"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return Session.query(BootstrapItem).all()

        db_path = tmp_path / "runtime-bootstrap-startup.db"
        get_db = SQLite(str(db_path))
        runtime = make_public_app(
            "bootstrap-startup",
            stacks=[Stack(BootstrapItem)],
            database=get_db,
            project_root=tmp_path,
        )
        write_initial_revision(runtime)
        with pytest.raises(SchemaValidationError) as exc_info, TestClient(runtime.app):
            pass

        assert exc_info.value.code == "database_missing"
        assert not db_path.exists()

    def test_default_startup_rejects_missing_column_without_mutating_data(
        self,
        tmp_path,
    ):
        class BootstrapExistingBlock(Model):
            __tablename__ = "bootstrap_existing_blocks"
            message_run_id: str
            sequence_order: int

            @GET("")
            def list_blocks(self, limit: int = 500) -> list[object]:
                return (
                    Session.query(BootstrapExistingBlock)
                    .order_by(BootstrapExistingBlock.sequence_order.asc())
                    .limit(limit)
                    .all()
                )

        db_path = tmp_path / "runtime-bootstrap-existing-column.db"
        get_db = SQLite(str(db_path))
        engine = get_db.build().engine
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE bootstrap_existing_blocks ("
                    "id VARCHAR(36) NOT NULL, "
                    "created_at DATETIME NOT NULL, "
                    "message_run_id VARCHAR NOT NULL, "
                    "sequence_order INTEGER NOT NULL, "
                    "CONSTRAINT pk_bootstrap_existing_blocks PRIMARY KEY (id))"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO bootstrap_existing_blocks "
                    "(id, created_at, message_run_id, sequence_order) "
                    "VALUES ('block-1', '2026-07-04 12:00:00', 'run-1', 1)"
                )
            )

        before = db_path.read_bytes()
        runtime = make_public_app(
            "bootstrap-existing-column",
            stacks=[Stack(BootstrapExistingBlock)],
            database=get_db,
            project_root=tmp_path,
        )
        write_initial_revision(runtime)
        with pytest.raises(SchemaValidationError) as exc_info, TestClient(runtime.app):
            pass

        columns = {
            column["name"] for column in inspect(engine).get_columns("bootstrap_existing_blocks")
        }
        assert exc_info.value.code == "schema_not_ready"
        assert "stackemic migrate" in str(exc_info.value)
        assert "updated_at" not in columns
        assert db_path.read_bytes() == before
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT id, created_at, message_run_id, sequence_order "
                    "FROM bootstrap_existing_blocks"
                )
            ).one()
        assert tuple(row) == ("block-1", "2026-07-04 12:00:00", "run-1", 1)

    def test_explicit_development_bootstrap_allows_create_then_read(self, tmp_path):
        class BootstrapItemCreate(Model):
            __tablename__ = "bootstrap_items_create"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[dict[str, object]]:
                return [
                    {"id": item.id, "name": item.name}
                    for item in Session.query(BootstrapItemCreate).all()
                ]

        db_path = tmp_path / "runtime-bootstrap-create.db"
        get_db = SQLite(str(db_path))
        resolved = get_db.build()
        app = make_public_app(
            "bootstrap-create",
            stacks=[Stack(BootstrapItemCreate)],
            database=get_db,
            project_root=tmp_path,
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        with TestClient(app.app) as client:
            db = resolved.session_local()
            try:
                created = BootstrapItemCreate(name="alpha")
                db.add(created)
                db.commit()
            finally:
                db.close()

            list_response = client.get("/bootstrap_items_create")
        assert list_response.status_code == 200
        payload = list_response.json()
        assert len(payload) == 1
        assert payload[0]["name"] == "alpha"

    def test_prefix_stored(self):
        """Test that the prefix parameter is stored on the instance."""

        class PrefixStoreItem(Model):
            __tablename__ = "items_prefix_store_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(PrefixStoreItem)], prefix="/api/v1")
        assert instance.prefix == "/api/v1"

    def test_repr(self):
        """Test __repr__ returns a meaningful string."""

        class ReprItem(Model):
            __tablename__ = "items_repr_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("myapp", stacks=[Stack(ReprItem)])
        r = repr(instance)
        assert "Stackemic" in r
        assert "myapp" in r


# ---------------------------------------------------------------------------
# Multiple models tests
# ---------------------------------------------------------------------------


class TestStackemicMultipleModels:
    """Tests for registering multiple models."""

    def test_two_models_both_accessible(self):
        """Test that two models produce endpoints for both."""

        class Alpha(Model):
            __tablename__ = "alpha_multi_test"
            id: int
            name: str

            @GET("")
            def list_alpha(self) -> list[dict[str, int]]:
                return [{"id": 1}]

        class Beta(Model):
            __tablename__ = "beta_multi_test"
            id: int
            name: str

            @GET("")
            def list_beta(self) -> list[dict[str, int]]:
                return [{"id": 2}]

        app = make_public_app("test", stacks=[Stack(Alpha), Stack(Beta)])
        client = TestClient(app.app)

        resp_a = client.get("/alpha_multi_test")
        assert resp_a.status_code == 200
        assert resp_a.json() == [{"id": 1}]

        resp_b = client.get("/beta_multi_test")
        assert resp_b.status_code == 200
        assert resp_b.json() == [{"id": 2}]

    def test_config_has_both_models(self):
        """Test that config graph contains specs for both models."""

        class Gamma(Model):
            __tablename__ = "gamma_cfg_test"
            id: int
            name: str

            @GET("")
            def list_gamma(self) -> list[object]:
                return []

        class Delta(Model):
            __tablename__ = "delta_cfg_test"
            id: int
            name: str

            @GET("")
            def list_delta(self) -> list[object]:
                return []

        app = make_public_app("test", stacks=[Stack(Gamma), Stack(Delta)])
        assert len(app.config.models) >= 2
        assert len(app.config.routes) >= 2


# ---------------------------------------------------------------------------
# set_router tests
# ---------------------------------------------------------------------------


class TestStackemicSetRouter:
    """Tests for mounting routes onto an external Starlette app."""

    def test_set_router_adds_routes(self):
        """Test set_router extends an existing Starlette app's routes."""
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        async def home(request):
            return JSONResponse({"page": "home"})

        external_app = Starlette(routes=[Route("/", home)])

        class SetRouterItem(Model):
            __tablename__ = "items_setrouter_test"
            id: int
            name: str

            @GET("")
            def list_items(self) -> list[object]:
                return []

        instance = make_public_app("test", stacks=[Stack(SetRouterItem)])
        instance.set_router(external_app)

        client = TestClient(external_app)

        # Original route still works
        resp_home = client.get("/")
        assert resp_home.status_code == 200
        assert resp_home.json() == {"page": "home"}

        # Stackemic route now also available
        resp_items = client.get("/items_setrouter_test")
        assert resp_items.status_code == 200
        assert resp_items.json() == []
