"""Unit tests for Stackemic standalone application class.

Tests cover:
- Initialization with various configurations
- Model registration via stacks= kwarg
- ConfigGraph construction
- ASGI interface
- set_router for mounting on existing apps
- Session factory and database metadata handling
"""

import asyncio
from contextlib import contextmanager
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from anyio.from_thread import start_blocking_portal
from sqlalchemy import inspect
from stackemic import GET, POST, BaseModel, Session, Stack
from stackemic.adapters.sdk import Adapter, AdapterBuildResult, VectorBackendBuildResult
from stackemic.core.contracts.config import ConfigGraph, ModelSpec, RouteSpec
from stackemic.databases import SQLite
from stackemic.databases.migrations import migration_connection, prepare_database
from stackemic.embeddings import (
    EmbedderSpec,
    EmbeddingBatch,
    EmbeddingIdentity,
    ThreadExecution,
)
from stackemic.plugins.sdk import PluginConfigurationError
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.runtime.services.sessions.config import open_session_lease
from stackemic.schema import Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import testing_database_for

from packages.stackemic.tests.conftest import make_test_documentation_contribution

try:
    import jwt as _jwt  # noqa: F401

    HAS_PYJWT = True
except Exception:
    HAS_PYJWT = False


# ---------------------------------------------------------------------------
# Helpers: minimal BaseModel subclass usable in tests
# ---------------------------------------------------------------------------

_MODEL_COUNTER = 0


def _make_model(name="TestModel", tablename="test_items"):
    """Create a minimal BaseModel subclass for testing.

    Each call produces a unique class name and table name so test-local
    models never collide across runtime/boot/bootstrap scenarios.
    """
    global _MODEL_COUNTER
    _MODEL_COUNTER += 1
    unique_name = f"{name}_{_MODEL_COUNTER}"
    unique_table = f"{tablename}_{_MODEL_COUNTER}"

    from stackemic import GET, BaseModel

    ns = {"__tablename__": unique_table}

    @GET("")
    def list_items(self):
        return []

    ns["list_items"] = list_items
    ns["name"] = ""  # a str field
    ns["__annotations__"] = {"name": str}

    return type(unique_name, (BaseModel,), ns)


def _stackemic(*args, **kwargs):
    from stackemic import Stackemic

    kwargs.setdefault("mode", "dev")
    kwargs.setdefault("schema_management", {"mode": "bootstrap"})
    return Stackemic(*args, **kwargs)


def _initialize_file_database(app) -> None:
    """Write the first revision of a file-backed test app and upgrade its database."""
    with migration_connection(app.database_runtime.engine) as connection:
        prepare_database(migration_target(app), connection, app=app)


@contextmanager
def _active_lifespan(app):
    lifespan = build_lifespan_context(app)(app.app)
    with start_blocking_portal(backend="asyncio") as portal:
        portal.call(lifespan.__aenter__)
        try:
            yield
        finally:
            portal.call(lifespan.__aexit__, None, None, None)


class _StatefulAsgiAdapter(Adapter):
    name = "stateful"
    output_kind = "asgi"

    def build(self, context):
        from types import SimpleNamespace

        class BareApp:
            def __init__(self):
                self.state = SimpleNamespace()

        return AdapterBuildResult(
            target=BareApp(),
            documentation=make_test_documentation_contribution(
                context.output_name, context.adapter_name
            ),
        )


class AppStackSourceSlice(Stack(BaseModel)):
    __tablename__ = "app_stack_source_slices"

    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[str] = mapped_column(String(255), nullable=False)

    @POST("")
    def create(self, run_id, content) -> BaseModel:
        row = AppStackSourceSlice(run_id=run_id, content=content)
        Session.add(row)
        Session.commit()
        return row

    @POST("clear")
    def clear(self, target_run_id: str) -> dict[str, int]:
        rows = Session.query(AppStackSourceSlice).filter_by(run_id=target_run_id).all()
        for row in rows:
            Session.delete(row)
        Session.commit()
        return {"deleted": len(rows)}

    @GET("for_run")
    def list_for_run(self, target_run_id: str) -> list[BaseModel]:
        return Session.query(AppStackSourceSlice).filter_by(run_id=target_run_id).all()


class _FakeVectorBackend:
    async def create_index(self, name, dimension, metric="cosine", **config):
        return None

    async def delete_index(self, name):
        return None

    async def list_indexes(self):
        return []

    async def get_index_info(self, name):
        return None

    async def upsert_vectors(self, index_name, vectors, metadata=None):
        return len(vectors)

    async def delete_vectors(self, index_name, ids, *, filters=None):
        return len(ids)

    async def query(self, query, **options):
        return None


class _FakeVectorBackendProvider:
    name = "fake_vectors"
    enabled = True

    def __init__(self):
        self.backend = _FakeVectorBackend()

    def build_vector_backend(self, *, files):
        return VectorBackendBuildResult(
            backend=self.backend,
            metadata={"uri": "memory://vectors"},
        )

    def vector_backend_config(self):
        return {"uri": "memory://vectors"}

    async def check_vector_readiness(self, app):
        return True


class _FakeEmbeddingProvider:
    batch_size = 8
    execution = ThreadExecution()

    def __init__(self, dimensions: int = 1) -> None:
        self.identity = EmbeddingIdentity(
            provider="test",
            model="fake",
            revision="1",
            dimensions=dimensions,
        )

    def spec(self) -> EmbedderSpec:
        return EmbedderSpec(
            f"{__name__}:_FakeEmbeddingProvider", {"dimensions": self.identity.dimensions}
        )

    def load(self) -> None:
        return None

    def embed(self, texts: list[str]) -> EmbeddingBatch:
        return EmbeddingBatch([[1.0] * self.identity.dimensions for _ in texts])


def test_stackemic_without_fastmcp_does_not_expose_mcp() -> None:
    from stackemic import GET, BaseModel

    class User(BaseModel):
        __tablename__ = "no_fastmcp_users"
        name: str

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

    app = _stackemic("no-fastmcp", stacks=[Stack(User)], database=testing_database_for([User]))

    assert not hasattr(app, "mcp")


def test_app_stack_executes_stack_operation_in_process_with_session_and_ctx() -> None:
    from stackemic import GET, POST, BaseModel, Session, Stack

    class User(Stack(BaseModel)):
        __tablename__ = "app_stack_users"

        name: str

        @POST("")
        def create(self, name) -> BaseModel:
            row = User(name=f"{self.ctx.prefix}-{name}")
            Session.add(row)
            return row

        @GET("")
        def list(self) -> list[BaseModel]:
            return Session.query(User).order_by(User.id).all()

    app = _stackemic(
        "app-stack",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[_StatefulAsgiAdapter()],
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
        ctx={"prefix": "sdk"},
    )

    with _active_lifespan(app):
        created = app.stack(User).create(name="Ada")
        rows = app.stack(User).list()

    assert created.name == "sdk-Ada"
    assert [row.name for row in rows] == ["sdk-Ada"]


def test_app_stack_executes_row_level_session_delete_for_persisted_rows() -> None:
    app = _stackemic(
        "app-stack-session-delete",
        stacks=[AppStackSourceSlice],
        database=testing_database_for([AppStackSourceSlice]),
        adapters=[_StatefulAsgiAdapter()],
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
    )

    with _active_lifespan(app):
        app.stack(AppStackSourceSlice).create(run_id="run-1", content="first")
        app.stack(AppStackSourceSlice).create(run_id="run-1", content="second")
        app.stack(AppStackSourceSlice).create(run_id="run-2", content="keep")

        assert app.stack(AppStackSourceSlice).clear(target_run_id="run-1") == {"deleted": 2}
        assert app.stack(AppStackSourceSlice).list_for_run(target_run_id="run-1") == []
        remaining = app.stack(AppStackSourceSlice).list_for_run(target_run_id="run-2")
    assert [row.content for row in remaining] == ["keep"]


def test_app_stack_composes_cross_stack_operations_without_http() -> None:
    from stackemic import GET, POST, BaseModel, Session, Stack

    class User(Stack(BaseModel)):
        __tablename__ = "app_stack_cross_users"

        name: str

        @POST("")
        def create(self, name) -> BaseModel:
            row = User(name=name)
            Session.add(row)
            return row

        @GET("by_name")
        def by_name(self, name) -> BaseModel | None:
            return Session.query(User).filter_by(name=name).first()

    class Audit(Stack(BaseModel)):
        __tablename__ = "app_stack_cross_audits"

        message: str

        @POST("register")
        def register(self, name: str) -> dict[str, str]:
            created = User.create(name=name)
            found = User.by_name(name=name)
            row = Audit(message=f"registered:{found.name}")
            Session.add(row)
            return {"created": created.name, "message": row.message}

    app = _stackemic(
        "app-stack-cross",
        stacks=[User, Audit],
        database=testing_database_for([User, Audit]),
        adapters=[_StatefulAsgiAdapter()],
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
    )

    with _active_lifespan(app):
        assert app.stack(Audit).register(name="Ada") == {
            "created": "Ada",
            "message": "registered:Ada",
        }


def test_app_stack_preserves_policy_fail_closed_behavior() -> None:
    from stackemic import GET, BaseModel, Stack
    from stackemic.errors import PermissionDeniedError

    class User(Stack(BaseModel)):
        __tablename__ = "app_stack_policy_users"

        name: str

        @GET("ping")
        def ping(self) -> dict[str, bool]:
            return {"ok": True}

    app = _stackemic(
        "app-stack-policy",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[_StatefulAsgiAdapter()],
    )

    with _active_lifespan(app):
        with pytest.raises(PermissionDeniedError, match="Authentication required"):
            app.stack(User).ping()


def test_vector_backend_provider_enables_runtime_vector_capability() -> None:
    from stackemic import GET, BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_vector_capability_probe"

        @GET("capabilities")
        def capabilities(self) -> dict[str, object]:
            vectors = self.capabilities.vectors
            return {
                "enabled": vectors.enabled,
                "backend": vectors.metadata.get("backend"),
            }

    vector_backend_provider = _FakeVectorBackendProvider()
    embeddings = {"semantic": _FakeEmbeddingProvider()}
    app = _stackemic(
        "app-stack-vectors",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        adapters=[_StatefulAsgiAdapter()],
        vectors=vector_backend_provider,
        embeddings=embeddings,
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
    )

    assert app.vector_backend is vector_backend_provider.backend
    assert app.embedding_runtime.names == frozenset(embeddings)
    assert app.vector_backend_configs["fake_vectors"]["uri"] == "memory://vectors"
    assert app.has_runtime_capability("vectors") is True
    with _active_lifespan(app):
        assert app.stack(Probe).capabilities() == {
            "enabled": True,
            "backend": "fake_vectors",
        }


def test_vector_backend_is_rejected_from_transport_adapters() -> None:
    from stackemic import BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_vector_backend_rejected"

        name: str

    with pytest.raises(TypeError, match=r"pass it as Stackemic\(\.\.\., vectors="):
        _stackemic(
            "app-stack-vectors-in-adapters",
            stacks=[Probe],
            database=testing_database_for([Probe]),
            adapters=[_StatefulAsgiAdapter(), _FakeVectorBackendProvider()],
        )


def test_embeddings_without_vector_backend_build_a_runtime() -> None:
    from stackemic import BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_embedding_without_vectors"

        name: str

    app = _stackemic(
        "app-stack-embedding-without-vectors",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        embeddings={"semantic": _FakeEmbeddingProvider()},
    )

    assert app.vector_backend is None
    assert app.embedding_runtime.names == frozenset({"semantic"})


@pytest.mark.parametrize(
    "embeddings",
    [
        [],
        {"": _FakeEmbeddingProvider()},
        {" semantic ": _FakeEmbeddingProvider()},
    ],
)
def test_embedding_registry_shape_is_strict(embeddings) -> None:
    from stackemic import BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_invalid_embedding_registry"

        name: str

    with pytest.raises(TypeError, match="embeddings|Embedding registry"):
        _stackemic(
            "app-stack-invalid-embedding-registry",
            stacks=[Probe],
            database=testing_database_for([Probe]),
            vectors=_FakeVectorBackendProvider(),
            embeddings=embeddings,
        )


@pytest.mark.parametrize("provider", [None, "openai", object()])
def test_embedding_registry_values_are_explicit_providers(provider) -> None:
    from stackemic import BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_invalid_embedding_provider"

        name: str

    with pytest.raises(TypeError, match="stackemic.embeddings.Embedder"):
        _stackemic(
            "app-stack-invalid-embedding-provider",
            stacks=[Probe],
            database=testing_database_for([Probe]),
            vectors=_FakeVectorBackendProvider(),
            embeddings={"semantic": provider},
        )


def test_singular_embedding_option_is_removed() -> None:
    from stackemic import BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_removed_singular_embedding"

        name: str

    with pytest.raises(TypeError, match="unexpected keyword argument 'embedding'"):
        _stackemic(
            "app-stack-removed-singular-embedding",
            stacks=[Probe],
            database=testing_database_for([Probe]),
            embedding=lambda text: [1.0],
        )


def test_vector_model_embedding_name_must_exist_in_app_registry() -> None:
    from stackemic import Stack
    from stackemic.vectors import Embed, Vector, VectorModel

    class Document(VectorModel):
        __tablename__ = "app_stack_named_embedding_missing"

        text: Embed[Literal["semantic"]]
        vector: Vector[3]

    with pytest.raises(TypeError, match="Document selects unknown embedding 'semantic'"):
        _stackemic(
            "app-stack-named-embedding-missing",
            stacks=[Stack(Document)],
            database=testing_database_for([]),
            adapters=[_StatefulAsgiAdapter()],
            vectors=_FakeVectorBackendProvider(),
            embeddings={"other": _FakeEmbeddingProvider(dimensions=3)},
        )


def test_vector_model_embedding_dimension_must_match_provider() -> None:
    from stackemic import Stack
    from stackemic.vectors import Embed, Vector, VectorModel

    class Document(VectorModel):
        __tablename__ = "app_stack_named_embedding_dimension_mismatch"

        text: Embed[Literal["semantic"]]
        vector: Vector[3]

    with pytest.raises(TypeError, match=r"Document.*semantic.*declares 4 dimensions.*Vector\[3\]"):
        _stackemic(
            "app-stack-named-embedding-dimension-mismatch",
            stacks=[Stack(Document)],
            database=testing_database_for([]),
            adapters=[_StatefulAsgiAdapter()],
            vectors=_FakeVectorBackendProvider(),
            embeddings={"semantic": _FakeEmbeddingProvider(dimensions=4)},
        )


def test_invalid_vector_backend_provider_is_rejected() -> None:
    from stackemic import BaseModel, Stack

    class Probe(Stack(BaseModel)):
        __tablename__ = "app_stack_invalid_vectors"

        name: str

    with pytest.raises(TypeError, match=r"vectors=.*requires a vector backend provider"):
        _stackemic(
            "app-stack-invalid-vectors",
            stacks=[Probe],
            database=testing_database_for([Probe]),
            vectors=object(),
        )


def test_lancedb_vector_backend_provider_is_rejected_from_plugins_argument(tmp_path) -> None:
    from stackemic import BaseModel
    from stackemic.adapters.lancedb import LanceDB

    class Probe(BaseModel):
        __tablename__ = "app_stack_lancedb_not_plugin"

        name: str

    legacy_plugins = [LanceDB(uri=str(tmp_path / "lancedb"))]
    with pytest.raises(
        PluginConfigurationError,
        match=r"plugins\[0\] must be an initialized Plugin object implementing build\(ctx\)",
    ):
        _stackemic(
            "app-stack-lancedb-not-plugin",
            stacks=[Probe],
            database=testing_database_for([Probe]),
            adapters=[_StatefulAsgiAdapter()],
            plugins=legacy_plugins,
        )


@pytest.mark.asyncio
async def test_app_stack_runs_on_the_resource_loop_and_refuses_to_block_it() -> None:
    from stackemic import GET, BaseModel, Stack

    class User(Stack(BaseModel)):
        __tablename__ = "app_stack_loop_users"

        name: str

        @GET("ping")
        def ping(self) -> dict[str, bool]:
            return {"ok": True}

    app = _stackemic(
        "app-stack-loop",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[_StatefulAsgiAdapter()],
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
    )

    async with build_lifespan_context(app)(app.app):
        # This test loop runs the lifespan, so it is the application resource loop:
        # a blocking call here would wait for work that needs this same loop.
        with pytest.raises(RuntimeError, match="application resource loop thread"):
            app.stack(User).ping()
        assert await app.astack(User).ping() == {"ok": True}
        assert await asyncio.to_thread(app.stack(User).ping) == {"ok": True}


class TestStackemicInit:
    """Tests for Stackemic initialization."""

    def test_import_stackemic(self):
        """Test that Stackemic can be imported."""
        from stackemic import Stackemic

        assert Stackemic is not None

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_stores_database_runtime_metadata(self, tmp_path):
        from stackemic.databases import SQLite

        db_path = tmp_path / "stackemic-app-test.db"
        Model = _make_model()
        database = SQLite(str(db_path))
        app = _stackemic("test", stacks=[Stack(Model)], database=database, project_root=tmp_path)
        _initialize_file_database(app)

        assert app.database_url == f"sqlite:///{db_path}"
        assert app.database_runtime.engine is not None
        assert app.database_runtime.backend_name == "sqlite"

    def test_import_stackemic_config(self):
        """Test that ConfigGraph can be imported."""
        assert ConfigGraph is not None

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_requires_explicit_session_factory(self):
        """Stackemic constructor requires an explicit session factory."""

        Model = _make_model()
        with pytest.raises(
            TypeError,
            match="database is required",
        ):
            _stackemic("test", stacks=[Stack(Model)])  # type: ignore[call-arg]

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_with_custom_SQLite(self, tmp_path):
        """Test initialization with an explicit SQLite session dependency."""

        Model = _make_model()
        db_path = tmp_path / "stackemic-app-test.db"
        dep = SQLite(str(db_path))
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=dep,
            project_root=tmp_path,
        )
        _initialize_file_database(app)
        assert app.database_url == f"sqlite:///{db_path}"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_stores_ctx_config(self):
        """Test app-level context is stored for request execution."""

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            ctx={"tenant_id": "tenant-1"},
        )
        assert dict(app.ctx) == {"tenant_id": "tenant-1"}

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_accepts_callable_ctx_provider(self):
        """Test callable ctx provider is preserved on app instance."""

        calls = {}

        def provider(*, request, route, payload, app):  # pragma: no cover - passthrough behavior
            calls["called"] = True
            assert isinstance(route, RouteSpec)
            assert app is not None
            return {"tenant_id": "tenant-2"}

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            ctx=provider,
        )

        assert app.ctx is provider
        assert calls == {}

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_rejects_legacy_db_url_positional_argument(self):
        """Legacy constructor shape with positional db_url is removed."""

        Model = _make_model()
        with pytest.raises(TypeError):
            _stackemic("test", "sqlite:///test.db", stacks=[Stack(Model)])

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_with_debug_errors(self):
        """Test initialization with debug_errors flag."""

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            debug_errors=False,
        )
        assert app.debug_errors is False

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_debug_errors_default_false_in_auto_test_mode(self):
        """Test that auto test mode redacts errors by default."""

        from stackemic import Stackemic

        Model = _make_model()
        app = Stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
        )
        assert app.debug_errors is False

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_debug_errors_default_true_in_dev_mode(self):
        """Test that dev mode exposes debug errors by default."""

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            mode="dev",
        )
        assert app.debug_errors is True

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_debug_errors_explicit_false_overrides_dev_mode(self):
        """Test explicit redaction still wins in dev mode."""

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            mode="dev",
            debug_errors=False,
        )
        assert app.debug_errors is False

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_with_custom_prefix(self):
        """Test initialization with custom prefix."""

        Model = _make_model()
        app = _stackemic(
            "test", stacks=[Stack(Model)], database=testing_database_for([Model]), prefix="/v1"
        )
        assert app.prefix == "/v1"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_prefix_trailing_slash_stripped(self):
        """Test that trailing slash on prefix is stripped."""

        Model = _make_model()
        app = _stackemic(
            "test", stacks=[Stack(Model)], database=testing_database_for([Model]), prefix="/v1/"
        )
        assert app.prefix == "/v1"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_requires_stacks(self):
        """Test that stacks= is required and must be non-empty."""

        with pytest.raises((TypeError, ValueError)):
            _stackemic("test", stacks=[], database=testing_database_for([]))

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_rejects_non_class_model(self):
        """Test that passing a non-class as model raises TypeError."""

        with pytest.raises(TypeError):
            _stackemic(
                "test", stacks=["not_a_class"], database=testing_database_for(["not_a_class"])
            )

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_with_cors_disabled(self):
        """Test initialization with CORS disabled."""

        Model = _make_model()
        app = _stackemic(
            "test", stacks=[Stack(Model)], database=testing_database_for([Model]), cors=False
        )
        assert app.cors is False

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_init_with_session_factory(self):
        """Test initialization with a session factory."""

        Model = _make_model()
        with pytest.raises(
            TypeError,
            match="database must implement the Stackemic DatabaseAdapter protocol",
        ):
            _stackemic("test", stacks=[Stack(Model)], database="bad")

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_explicit_development_bootstrap_creates_missing_schema(self, tmp_path):

        Model = _make_model(name="ManagedSchema", tablename="managed_schema")
        dep = SQLite(str(tmp_path / "managed-schema.db"))
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=dep,
            project_root=tmp_path,
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        with TestClient(app.app):
            pass
        assert inspect(dep.build().engine).has_table(Model.__tablename__) is True

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_explicit_schema_bootstrap_allows_runtime_init(self, tmp_path):

        Model = _make_model(name="PublicSchema", tablename="public_schema")
        dep = SQLite(str(tmp_path / "public-schema.db"))
        app = _stackemic("test", stacks=[Stack(Model)], database=dep, project_root=tmp_path)
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        with TestClient(app.app):
            pass

        assert inspect(dep.build().engine).has_table(Model.__tablename__) is True

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_unmanaged_session_factory_does_not_auto_bootstrap_schema(self):

        Model = _make_model(name="UnmanagedSchema", tablename="unmanaged_schema")

        class _Session:
            def close(self):
                return None

        class _UnmanagedFactory:
            def __call__(self):
                yield _Session()

        session_factory = _UnmanagedFactory()
        setattr(session_factory, "engine", None)
        setattr(session_factory, "db_url", "sqlite://")

        with pytest.raises(
            TypeError,
            match="database must implement the Stackemic DatabaseAdapter protocol",
        ):
            _stackemic("test", stacks=[Stack(Model)], database=session_factory)

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_sqlite_auto_bootstraps_schema_by_default(self, tmp_path):

        Model = _make_model(name="GenericSqlAlchemy", tablename="generic_sqlalchemy")
        db_path = tmp_path / "generic-sqlalchemy.db"
        dep = SQLite(str(db_path))

        app = _stackemic("test", stacks=[Stack(Model)], database=dep, project_root=tmp_path)
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        with TestClient(app.app):
            pass

        assert inspect(dep.build().engine).has_table(Model.__tablename__) is True


class TestConfigGraph:
    """Tests for ConfigGraph."""

    def test_config_defaults(self):
        """Test default configuration values."""
        config = ConfigGraph()
        assert config.config_version == 2
        assert config.generated_at != ""
        assert config.hash != ""
        assert config.models == {}
        assert config.routes == []
        assert config.stacks == {}

    def test_config_add_model(self):
        """Test adding a model spec to ConfigGraph."""
        config = ConfigGraph()
        spec = ModelSpec(name="Item", tablename="items")
        config.add_model(spec)
        assert config.models == {spec.id: spec}

    def test_config_add_route(self):
        """Test adding a route spec to ConfigGraph."""
        config = ConfigGraph()
        spec = RouteSpec(
            id="Item:GET:/items",
            owner="Item",
            path="/items",
            http_method="GET",
            method_name="list_items",
        )
        config.add_route(spec)
        assert len(config.routes) == 1
        assert config.routes[0].path == "/items"

    def test_config_hash_changes_on_add(self):
        """Test that hash changes when content is added."""
        config = ConfigGraph()
        original_hash = config.hash

        spec = ModelSpec(name="Item", tablename="items")
        config.add_model(spec)

        assert config.hash != original_hash

    def test_config_to_dict(self):
        """Test ConfigGraph serialization to dict."""
        config = ConfigGraph()
        d = config.to_dict()

        assert "config_version" in d
        assert "generated_at" in d
        assert "hash" in d
        assert "models" in d
        assert "routes" in d
        assert "stacks" in d

    def test_config_get_routes_for_owner(self):
        """Test filtering routes by owner."""
        config = ConfigGraph()
        config.add_route(
            RouteSpec(
                id="A:GET:/a",
                owner="A",
                path="/a",
                http_method="GET",
                method_name="list_a",
            )
        )
        config.add_route(
            RouteSpec(
                id="B:GET:/b",
                owner="B",
                path="/b",
                http_method="GET",
                method_name="list_b",
            )
        )

        a_routes = config.get_routes_for_owner("A")
        assert len(a_routes) == 1
        assert a_routes[0].owner == "A"


class TestStackemicModels:
    """Tests for model registration."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_single_model_registered(self):
        """Test that a single model is registered."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        # _stacks should contain at least one entry
        assert len(app._stacks) >= 1

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_multiple_models_registered(self):
        """Test registering multiple models."""

        ModelA = _make_model("ModelA", "model_a")
        ModelB = _make_model("ModelB", "model_b")

        app = _stackemic(
            "test",
            stacks=[Stack(ModelA), Stack(ModelB)],
            database=testing_database_for([ModelA, ModelB]),
        )
        assert len(app._stacks) == 2

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_config_built_from_models(self):
        """Test that config is built from registered models."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        assert app.config is not None
        # Config should have at least one route
        assert len(app.config.routes) >= 1


class TestStackemicUnit:
    """Tests for the core Stackemic runtime instance contract."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_default_runtime_exposes_primary_output(self):

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        assert "starlette" in app.outputs
        assert app.outputs["starlette"].target is app.app
        assert app.adapter_contexts["starlette"].is_primary is True
        assert app.adapter_contexts["starlette"].output_name == "starlette"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.asyncio
    async def test_default_runtime_remains_asgi_callable(self):

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        scope = {"type": "http", "method": "GET", "path": "/test_items", "headers": []}
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        send = AsyncMock()

        await app(scope, receive, send)


class TestStackemicApp:
    """Tests for the underlying Starlette app."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_app_is_built(self):
        """Test that .app is built eagerly on construction."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        starlette_app = app.app
        assert starlette_app is not None

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_app_is_starlette_instance(self):
        """Test that .app is a Starlette instance."""
        from starlette.applications import Starlette

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))
        assert isinstance(app.app, Starlette)

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_routes_are_built(self):
        """Test that .routes is populated."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))
        assert isinstance(app.routes, list)
        assert len(app.routes) >= 1


class TestStackemicASGI:
    """Tests for ASGI interface."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.asyncio
    async def test_asgi_callable(self):
        """Test that Stackemic is ASGI callable via __call__."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        # Create mock ASGI components
        scope = {"type": "http", "method": "GET", "path": "/test_items", "headers": []}
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        send = AsyncMock()

        # Should not raise -- delegates to underlying Starlette app
        await app(scope, receive, send)

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.asyncio
    async def test_asgi_delegates_to_starlette(self):
        """Test that __call__ delegates to self.app."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        mock_app = AsyncMock()
        app.app = mock_app

        scope = {"type": "http"}
        receive = AsyncMock()
        send = AsyncMock()

        await app(scope, receive, send)
        mock_app.assert_awaited_once_with(scope, receive, send)


class TestStackemicSetRouter:
    """Tests for set_router (mounting on existing app)."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_set_router_extends_app_routes(self):
        """Test that set_router extends an existing app's routes."""
        from starlette.applications import Starlette

        Model = _make_model()
        stackemic_app = _stackemic(
            "test", stacks=[Stack(Model)], database=testing_database_for([Model])
        )

        existing_app = Starlette()
        original_count = len(existing_app.routes)

        stackemic_app.set_router(existing_app)
        assert len(existing_app.routes) > original_count

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_set_router_rejects_non_starlette(self):
        """Test that set_router raises TypeError for invalid app."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        with pytest.raises(TypeError, match="Cannot mount routes"):
            app.set_router("not_an_app")


class TestStackemicRepr:
    """Tests for __repr__."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_repr(self):
        """Test string representation."""

        Model = _make_model()
        app = _stackemic("myapp", stacks=[Stack(Model)], database=testing_database_for([Model]))
        r = repr(app)
        assert "myapp" in r
        assert "Stackemic" in r


class TestStackemicDependencies:
    """Tests for policy callbacks and defaults."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_auth_policy_stored(self):
        """Test that auth_policy is stored."""

        def auth_policy(spec, request, config):
            pass

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            auth_policy=auth_policy,
        )
        assert app.auth_policy is auth_policy

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT required")
    def test_auth_config_stored(self):
        """Test that auth config is stored."""
        pytest.importorskip("stackemic.plugins.auth")
        from stackemic.plugins.auth import Auth, AuthConfig

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            plugins=[
                Auth(
                    AuthConfig(
                        user_model=Model, jwt={"secret_key": "test-secret-test-secret-test-secret"}
                    )
                )
            ],
        )
        assert isinstance(app.auth, AuthConfig)
        assert app.auth.user_model is Model
        assert app.auth.jwt["secret_key"] == "test-secret-test-secret-test-secret"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT required")
    def test_auth_with_explicit_session_factory(self):
        """Auth config remains supported with explicit session factory."""
        pytest.importorskip("stackemic.plugins.auth")
        from stackemic.plugins.auth import Auth, AuthConfig

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            plugins=[
                Auth(
                    AuthConfig(
                        user_model=Model, jwt={"secret_key": "test-secret-test-secret-test-secret"}
                    )
                )
            ],
        )
        assert isinstance(app.auth, AuthConfig)
        assert app.auth.user_model is Model

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT required")
    def test_auth_config_resolves_user_model_by_name(self):
        """Auth config resolves named user models when multiple stacks exist."""
        pytest.importorskip("stackemic.plugins.auth")
        from stackemic.plugins.auth import Auth, AuthConfig

        User = _make_model(name="User", tablename="users")
        AuditLog = _make_model(name="AuditLog", tablename="audit_logs")
        app = _stackemic(
            "test",
            stacks=[Stack(User), Stack(AuditLog)],
            database=testing_database_for([User, AuditLog]),
            plugins=[
                Auth(
                    AuthConfig(
                        jwt={"secret_key": "test-secret-test-secret-test-secret"},
                        user_model=User.__name__,
                    )
                )
            ],
        )
        assert isinstance(app.auth, AuthConfig)
        assert app.auth.user_model == User.__name__

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.skipif(not HAS_PYJWT, reason="PyJWT required")
    def test_auth_config_requires_user_model_when_multiple_persisted_models_exist(self):
        """Removed constructor auth= API rejects legacy payloads."""

        User = _make_model(name="User", tablename="users")
        AuditLog = _make_model(name="AuditLog", tablename="audit_logs")
        with pytest.raises(TypeError):
            _stackemic(
                "test",
                stacks=[Stack(User), Stack(AuditLog)],
                database=testing_database_for([User, AuditLog]),
                auth={"jwt": {"secret_key": "test-secret-test-secret-test-secret"}},
            )

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_validation_policy_stored(self):
        """Test that validation_policy is stored."""

        def validation_policy(spec, kwargs, request, config):
            pass

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            validation_policy=validation_policy,
        )
        assert app.validation_policy is validation_policy

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_events_policy_stored(self):
        """Test that events_policy is stored."""

        def events_policy(phase, spec, data):
            pass

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            events_policy=events_policy,
        )
        assert app.events_policy is events_policy

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_rate_limit_policy_stored(self):
        """Test that rate_limit_policy is stored."""

        def rate_limit_policy(spec, request, config):
            return {}

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            rate_limit_policy=rate_limit_policy,
        )
        assert app.rate_limit_policy is rate_limit_policy


class TestStackemicSeeding:
    """Tests for explicit runtime seeding."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_accepts_model_key_seeds_for_registered_model(self, tmp_path):

        User = _make_model(name="SeedUser", tablename="seed_users")
        dep = SQLite(str(tmp_path / "seed-users.db"))
        app = _stackemic(
            "test",
            stacks=[Stack(User)],
            database=dep,
            project_root=tmp_path,
            seeds={User: [{"name": "alice"}, {"name": "bob"}]},
            seed_on_startup=True,
        )
        _initialize_file_database(app)
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        with TestClient(app.app):
            pass

        session_factory = dep.build().session_factory
        session, closer = open_session_lease(session_factory)
        try:
            rows = session.query(User).all()
        finally:
            closer()
        assert len(rows) == 2
        assert {row.name for row in rows} == {"alice", "bob"}

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_unknown_model_key_rejected(self, tmp_path):
        from sqlalchemy import String
        from sqlalchemy.orm import mapped_column
        from stackemic import BaseModel

        User = _make_model(name="SeedKnown", tablename="seed_known")

        class Unknown(BaseModel):
            __tablename__ = "seed_unknown"
            name: str = mapped_column(String)

        dep = SQLite(str(tmp_path / "seed-unknown.db"))

        with pytest.raises(ValueError):
            _stackemic(
                "test",
                stacks=[Stack(User)],
                database=dep,
                project_root=tmp_path,
                seeds={Unknown: [{"name": "x"}]},
            )

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_non_dict_row_raises(self, tmp_path):

        User = _make_model(name="SeedUserInvalid", tablename="seed_user_invalid")
        dep = SQLite(str(tmp_path / "seed-invalid.db"))

        with pytest.raises(TypeError, match="Seed rows must be mapping objects"):
            _stackemic(
                "test",
                stacks=[Stack(User)],
                database=dep,
                project_root=tmp_path,
                seeds={User: ["not-a-dict"]},
            )

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_seed_on_startup_false_does_not_insert(self, tmp_path):

        User = _make_model(name="SeedNoStartup", tablename="seed_no_startup")
        dep = SQLite(str(tmp_path / "seed-no-startup.db"))
        app = _stackemic(
            "test",
            stacks=[Stack(User)],
            database=dep,
            project_root=tmp_path,
            seeds={User: [{"name": "alice"}]},
        )
        _initialize_file_database(app)

        session_factory = dep.build().session_factory
        session, closer = open_session_lease(session_factory)
        try:
            assert session.query(User).count() == 0
        finally:
            closer()

        app.apply_seeds(profile="default", session_factory=dep.build().session_factory)
        session_factory = dep.build().session_factory
        session, closer = open_session_lease(session_factory)
        try:
            assert session.query(User).count() == 1
        finally:
            closer()

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_apply_seeds_profile_matches_model_keys(self, tmp_path):
        from stackemic import BaseModel, Stack

        class SeedProfileUser(BaseModel):
            __tablename__ = "seed_profile_users"
            name: str

        class SeedProfileOrder(BaseModel):
            __tablename__ = "seed_profile_orders"
            user_id: str
            status: str

        UserOrderStack = Stack(SeedProfileUser, SeedProfileOrder)
        dep = SQLite(str(tmp_path / "seed-profile.db"))

        app = _stackemic(
            "test",
            stacks=[UserOrderStack],
            database=dep,
            project_root=tmp_path,
            seeds={
                SeedProfileUser: [{"name": "admin"}],
                SeedProfileOrder: [{"user_id": "admin", "status": "draft"}],
            },
            seed_profile="seed_profile",
        )
        _initialize_file_database(app)

        app.seed_on_startup = False
        app.apply_seeds(profile="seed_profile", session_factory=dep.build().session_factory)

        session_factory = dep.build().session_factory
        session, closer = open_session_lease(session_factory)
        try:
            assert session.query(SeedProfileUser).count() == 1
            assert session.query(SeedProfileOrder).count() == 1
            assert session.query(SeedProfileUser).first().name == "admin"
            assert session.query(SeedProfileOrder).first().status == "draft"
        finally:
            closer()

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_apply_seeds_profile_mismatch_noop(self, tmp_path):

        User = _make_model(name="SeedProfileNoop", tablename="seed_profile_noop")
        dep = SQLite(str(tmp_path / "seed-profile-noop.db"))
        app = _stackemic(
            "test",
            stacks=[Stack(User)],
            database=dep,
            project_root=tmp_path,
            seeds={User: [{"name": "alice"}]},
            seed_profile="production",
        )
        _initialize_file_database(app)

        app.apply_seeds(profile="dev", session_factory=dep.build().session_factory)

        session_factory = dep.build().session_factory
        session, closer = open_session_lease(session_factory)
        try:
            assert session.query(User).count() == 0
        finally:
            closer()


class TestStackemicAuditAccessor:
    """Tests for instance-bound audit capability accessor."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_stackemic_has_audit_accessor(self):
        from stackemic.runtime.serve.context_services.audit import AuditAPI

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))
        assert isinstance(app.audit, AuditAPI)
        assert app.audit.app is app

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_audit_accessor_current_requires_context(self):
        from stackemic.runtime.serve.context_services.audit import clear_current_audit_api

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))
        clear_current_audit_api()

        with pytest.raises(RuntimeError, match="No active audit context"):
            app.audit.current()

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_audit_accessor_supports_explicit_logging(self):

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))
        app.audit.clear_entries()

        app.audit.log_create("orders", "order-1", status="draft")

        entries = app.audit.get_entries(table_name="orders")
        assert len(entries) == 1
        assert entries[0].record_id == "order-1"
        assert entries[0].extra["status"] == "draft"


class TestStackemicEventsAccessor:
    """Tests for instance-bound events capability accessor."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_stackemic_has_events_accessor(self):
        from stackemic.runtime.serve.context_services.events import EventsAPI

        Model = _make_model()
        app = _stackemic(
            "helpdesk-api", stacks=[Stack(Model)], database=testing_database_for([Model])
        )
        assert isinstance(app.events, EventsAPI)
        assert app.events.app is app
        assert app.events.stack_name == "helpdesk_api"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_events_accessor_current_requires_context(self):

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        with pytest.raises(RuntimeError, match="No active events context"):
            app.events.current()


class TestStackemicMiddlewareConfig:
    """Tests for constructor and runtime middleware wiring."""

    class HeaderMiddleware:
        def __init__(self, app, *, header_name="x-test", header_value="1"):
            self.app = app
            self.header_name = header_name.encode("latin-1")
            self.header_value = str(header_value).encode("latin-1")

        async def __call__(self, scope, receive, send):
            async def send_with_header(message):
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", []))
                    headers.append((self.header_name, self.header_value))
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_with_header)

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_constructor_middlewares_applied(self):
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            middlewares=[
                (self.HeaderMiddleware, {"header_name": "x-stackemic", "header_value": "ok"})
            ],
            policy_defaults={"auth": {"enabled": False}},
        )

        client = TestClient(app.app)
        response = client.get(f"/{Model.__tablename__}")

        assert response.status_code == 200
        assert response.headers["x-stackemic"] == "ok"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_request_logging_true_adds_request_id_header(self):
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            request_logging=True,
            policy_defaults={"auth": {"enabled": False}},
        )

        client = TestClient(app.app)
        response = client.get(f"/{Model.__tablename__}")

        assert response.status_code == 200
        assert "x-request-id" in response.headers
        assert len(response.headers["x-request-id"]) > 0

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_request_logging_defaults_to_true_adds_request_id_header(self):
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            policy_defaults={"auth": {"enabled": False}},
        )

        client = TestClient(app.app)
        response = client.get(f"/{Model.__tablename__}")

        assert response.status_code == 200
        assert "x-request-id" in response.headers
        assert len(response.headers["x-request-id"]) > 0

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_request_logging_dict_passes_options(self):
        from stackemic.runtime.http.request_logging import RequestLoggingMiddleware

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            request_logging={"log_request_start": True, "excluded_paths": set()},
        )

        logging_middleware = [
            entry for entry in app.app.user_middleware if entry.cls is RequestLoggingMiddleware
        ]
        assert len(logging_middleware) == 1
        assert logging_middleware[0].kwargs["log_request_start"] is True
        assert logging_middleware[0].kwargs["excluded_paths"] == set()

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_runtime_request_logging_wiring_deduplicates_user_supplied_logging_middlewares(self):
        from stackemic.runtime.http.request_logging import (
            RequestIdMiddleware,
            RequestLoggingMiddleware,
        )

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            middlewares=[
                (RequestIdMiddleware, {}),
                (RequestLoggingMiddleware, {"excluded_paths": set()}),
            ],
            request_logging={"excluded_paths": set()},
            policy_defaults={"auth": {"enabled": False}},
        )

        middleware_classes = [entry.cls for entry in app.app.user_middleware]
        assert middleware_classes.count(RequestIdMiddleware) == 1
        assert middleware_classes.count(RequestLoggingMiddleware) == 1

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_request_id_middleware_applies_even_when_logging_disabled(self):
        from stackemic.runtime.http.request_logging import (
            RequestIdMiddleware,
            RequestLoggingMiddleware,
        )
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            request_logging=False,
            policy_defaults={"auth": {"enabled": False}},
        )

        middleware_classes = [entry.cls for entry in app.app.user_middleware]
        assert RequestIdMiddleware in middleware_classes
        assert RequestLoggingMiddleware not in middleware_classes

        client = TestClient(app.app)
        response = client.get(f"/{Model.__tablename__}")
        assert response.status_code == 200
        assert "x-request-id" in response.headers

        plugin_records = {
            record["name"]: record
            for record in app._plugin_manager.describe_applications()
            if record["scope"]["kind"] == "app"
        }
        assert plugin_records["secure_headers"]["source"] == "default"
        assert plugin_records["request_id"]["source"] == "default"
        assert "request_logging" not in plugin_records

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_request_logging_invalid_type_raises(self):

        Model = _make_model()
        with pytest.raises(TypeError, match="`request_logging` must be bool or dict"):
            _stackemic(
                "test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                request_logging="enabled",
            )

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_add_middleware_runtime_method(self):
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model()
        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            policy_defaults={"auth": {"enabled": False}},
        )
        app.add_middleware(
            self.HeaderMiddleware,
            header_name="x-added-later",
            header_value="yes",
        )

        client = TestClient(app.app)
        response = client.get(f"/{Model.__tablename__}")

        assert response.status_code == 200
        assert response.headers["x-added-later"] == "yes"
        assert app.middlewares[-1][0] is self.HeaderMiddleware

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_middlewares_must_be_tuple_of_class_and_dict(self):

        Model = _make_model()
        with pytest.raises(TypeError, match="tuple"):
            _stackemic(
                "test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                middlewares=[self.HeaderMiddleware],
            )

        with pytest.raises(TypeError, match="options must be a dict"):
            _stackemic(
                "test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                middlewares=[(self.HeaderMiddleware, "invalid")],
            )

    def test_middlewares_require_application_add_middleware(self):
        from stackemic.adapters.fastmcp import FastMCPAdapter

        class MinimalAsgiAdapter(Adapter):
            name = "minimal"
            output_kind = "asgi"

            def build(self, context):
                class BareApp:
                    pass

                return AdapterBuildResult(
                    target=BareApp(),
                    documentation=make_test_documentation_contribution(
                        context.output_name, context.adapter_name
                    ),
                )

        Model = _make_model()
        with pytest.raises(TypeError, match=r"\.state"):
            _stackemic(
                "test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                adapters=[MinimalAsgiAdapter()],
                cors=False,
                middlewares=[(self.HeaderMiddleware, {})],
            )

        class StatefulAsgiAdapter(Adapter):
            name = "stateful"
            output_kind = "asgi"

            def build(self, context):
                from types import SimpleNamespace

                class BareApp:
                    def __init__(self):
                        self.state = SimpleNamespace()
                        self.middlewares = []

                    def add_middleware(self, middleware_class, **options):
                        self.middlewares.append((middleware_class, options))

                return AdapterBuildResult(
                    target=BareApp(),
                    documentation=make_test_documentation_contribution(
                        context.output_name, context.adapter_name
                    ),
                )

        app = _stackemic(
            "test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            adapters=[StatefulAsgiAdapter(), FastMCPAdapter()],
            cors=False,
            middlewares=[
                (self.HeaderMiddleware, {"header_name": "x-added-later", "header_value": "yes"})
            ],
        )
        assert app.app.state.stackemic_instance is app
        assert any(
            entry[0] is self.HeaderMiddleware
            and entry[1]["header_name"] == "x-added-later"
            and entry[1]["header_value"] == "yes"
            for entry in app.app.middlewares
        )
        assert not hasattr(app.outputs["fastmcp"].target, "state")


class TestStackemicConfig:
    """Tests for config attribute."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_config_is_config_graph(self):
        """Test that .config is a ConfigGraph instance."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))
        assert isinstance(app.config, ConfigGraph)

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_config_has_routes(self):
        """Test that config contains routes from registered models."""

        Model = _make_model()
        app = _stackemic("test", stacks=[Stack(Model)], database=testing_database_for([Model]))

        assert len(app.config.routes) >= 1
        # At least one route should reference our model (name includes counter suffix)
        owners = {r.owner for r in app.config.routes}
        assert any(o.startswith("TestModel") for o in owners), f"Expected TestModel_* in {owners}"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_config_with_prefix(self):
        """Test that prefix is applied to config routes."""

        Model = _make_model()
        app = _stackemic(
            "test", stacks=[Stack(Model)], database=testing_database_for([Model]), prefix="/api"
        )

        # At least one route path should start with /api
        paths = [r.path for r in app.config.routes]
        assert any(p.startswith("/api") for p in paths), f"No /api prefix found in {paths}"


class TestStackemicVectorBinding:
    """Tests for in-process vector backend binding and clearing."""

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_app_stack_vectors_bind_and_clear(self):
        from stackemic import GET, BaseModel, Stack
        from stackemic.vectors.proxy import Vectors

        class VectorBoundItem(BaseModel):
            __tablename__ = "app_stack_vbind_items"
            name: str

            @GET("check")
            def check(self) -> dict[str, bool]:
                backend = Vectors.get()
                assert backend is not None
                return {"bound": True}

        app = _stackemic(
            "app-stack-vbind",
            stacks=[Stack(VectorBoundItem)],
            database=testing_database_for([VectorBoundItem]),
            adapters=[_StatefulAsgiAdapter()],
            policy_defaults={"auth": {"enabled": False}},
            auth_policy=lambda spec, request, config: None,
        )
        fake_backend = object()
        app.__dict__["vector_backend"] = fake_backend

        assert Vectors.get() is None
        with _active_lifespan(app):
            result = app.stack(VectorBoundItem).check()
        assert result == {"bound": True}
        assert Vectors.get() is None

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    @pytest.mark.asyncio
    async def test_app_astack_vectors_bind_and_clear(self):
        from stackemic import GET, BaseModel, Stack
        from stackemic.vectors.proxy import Vectors

        class AsyncVectorBoundItem(BaseModel):
            __tablename__ = "app_astack_vbind_items"
            name: str

            @GET("check")
            def check(self) -> dict[str, bool]:
                backend = Vectors.get()
                assert backend is not None
                return {"bound": True}

        app = _stackemic(
            "app-astack-vbind",
            stacks=[Stack(AsyncVectorBoundItem)],
            database=testing_database_for([AsyncVectorBoundItem]),
            adapters=[_StatefulAsgiAdapter()],
            policy_defaults={"auth": {"enabled": False}},
            auth_policy=lambda spec, request, config: None,
        )
        fake_backend = object()
        app.__dict__["vector_backend"] = fake_backend

        assert Vectors.get() is None
        async with build_lifespan_context(app)(app.app):
            result = await app.astack(AsyncVectorBoundItem).check()
        assert result == {"bound": True}
        assert Vectors.get() is None
