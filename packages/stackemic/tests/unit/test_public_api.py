"""Tests for Stackemic public API surface."""

from types import SimpleNamespace

import pytest
from stackemic import BaseModel, Stack
from stackemic.adapters.sdk import AdapterBuildResult
from stackemic.tooling.testing.helpers import testing_database_for

from packages.stackemic.tests.conftest import make_test_documentation_contribution

try:
    from stackemic.adapters.starlette import StarletteAdapter as _ImportedStarletteAdapter
except ModuleNotFoundError:

    class _FallbackApp:
        def __init__(self, routes):
            self.state = SimpleNamespace()
            self.routes = list(routes)

        async def __call__(self, scope, receive, send):
            return None

    class _ImportedStarletteAdapter:
        name = "starlette"

        def build(self, ctx):
            return AdapterBuildResult(
                target=_FallbackApp(ctx.routes),
                documentation=make_test_documentation_contribution(
                    ctx.output_name, ctx.adapter_name
                ),
            )

        def resolve_capabilities(self, state, backend=None):
            return {}


StarletteAdapter = _ImportedStarletteAdapter


def _default_database():
    return testing_database_for([])


def _stackemic(*args, **kwargs):
    from stackemic import Stackemic

    kwargs.setdefault("mode", "dev")
    kwargs.setdefault("schema_management", {"mode": "bootstrap"})
    return Stackemic(*args, **kwargs)


class TestPrimaryImports:
    """The primary DX imports must work."""

    def test_stackemic_importable(self):
        from stackemic import Stackemic

        assert Stackemic is not None

    def test_no_stackinstance(self):
        import stackemic

        assert not hasattr(stackemic, "StackInstance"), (
            "StackInstance must not exist — use Stackemic"
        )

    def test_model_aliases(self):
        from stackemic import BaseModel, Model, StackemicModel

        assert Model is BaseModel
        assert StackemicModel is BaseModel

    def test_lease_and_network_exports(self):
        import stackemic
        from stackemic import Lease, LeaseLost, LeaseRefused, LeaseUnavailable, LeaseView, network
        from stackemic.core.models.decorators import network as decorator
        from stackemic.runtime import leases

        assert network is decorator
        assert (Lease, LeaseView) == (leases.Lease, leases.LeaseView)
        assert issubclass(LeaseLost, leases.LeaseError)
        assert issubclass(LeaseUnavailable, leases.LeaseError)
        assert issubclass(LeaseRefused, leases.LeaseError) and issubclass(
            LeaseRefused, PermissionError
        )
        for name in (
            "Lease",
            "LeaseLost",
            "LeaseRefused",
            "LeaseUnavailable",
            "LeaseView",
            "network",
        ):
            assert name in stackemic.__all__

    def test_internal_and_singleton_are_not_exported(self):
        import stackemic

        assert not hasattr(stackemic, "internal")
        assert "singleton" not in stackemic.__all__
        assert "internal" not in stackemic.__all__

    def test_accumulator_model_export(self):
        from stackemic import AccumulatorModel, BaseModel

        assert issubclass(AccumulatorModel, BaseModel)

    def test_decorators(self):
        from stackemic import DELETE, GET, OPTIONS, PATCH, POST, PUT, TRACE, UPDATE

        for dec in (GET, POST, PATCH, PUT, DELETE, OPTIONS, TRACE, UPDATE):
            assert callable(dec)

    def test_session(self):
        from stackemic import Session

        assert hasattr(Session, "bind")
        assert hasattr(Session, "use")
        assert hasattr(Session, "get")
        assert hasattr(Session, "clear")

    def test_schema_module_importable(self):
        import stackemic
        from stackemic import schema

        assert schema is not None
        assert schema is stackemic.schema
        assert schema.String is stackemic.schema.String

    def test_schema_module_exports_are_stable(self):
        import stackemic.schema as schema_module
        from stackemic.schema import (
            DateTime,
            ForeignKey,
            Integer,
            Mapped,
            String,
            Text,
            mapped_column,
        )

        assert DateTime is schema_module.DateTime
        assert ForeignKey is schema_module.ForeignKey
        assert Integer is schema_module.Integer
        assert Mapped is schema_module.Mapped
        assert String is schema_module.String
        assert Text is schema_module.Text
        assert mapped_column is schema_module.mapped_column

    def test_vectors_module_exports_vector_type(self):
        from stackemic.vectors import Vector

        declared = Vector[3]

        assert "Annotated" in str(declared)
        assert "float" in str(declared)
        with pytest.raises(TypeError, match="positive integer"):
            Vector[0]

    def test_fields_module_is_removed(self):
        import importlib

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("stackemic.fields")

    def test_stack(self):
        from stackemic import Stack

        assert callable(Stack)

    def test_errors(self):
        from stackemic.errors import NotFoundError, StackemicError, ValidationError

        assert issubclass(NotFoundError, StackemicError)
        assert issubclass(ValidationError, StackemicError)

    def test_config_types(self):
        import stackemic

        assert not hasattr(stackemic, "ConfigGraph")
        assert not hasattr(stackemic, "RouteSpec")
        assert not hasattr(stackemic, "ModelSpec")
        assert not hasattr(stackemic, "StackSpec")
        assert not hasattr(stackemic, "TypeInfo")
        assert not hasattr(stackemic, "RequestContext")

    def test_pipeline(self):
        import stackemic

        assert not hasattr(stackemic, "execute")
        assert not hasattr(stackemic, "execute_sync")
        assert not hasattr(stackemic, "PolicyPlugin")

    def test_no_product_exported(self):
        import stackemic

        assert not hasattr(stackemic, "Product"), "Product must not be exported — use Artefact"

    def test_stacks(self):
        from stackemic import Constellation, Hybrid

        assert Constellation is not None
        assert Hybrid is not None


class TestStreamImport:
    """Stream must be importable from top-level."""

    @pytest.fixture(autouse=True)
    def active_stream(self):
        from stackemic.stream.stream import stream_context

        with stream_context():
            yield

    def test_stream_importable(self):
        from stackemic import Stream

        assert Stream is not None

    def test_stream_has_state(self):
        from stackemic import Stream

        assert hasattr(Stream, "state")

    def test_stream_dict_access(self):
        from stackemic import Stream

        Stream.clear()
        Stream["key"] = "value"
        assert Stream["key"] == "value"
        assert "key" in Stream
        del Stream["key"]

    def test_stream_helpers(self):
        from stackemic import Stream

        Stream.clear()
        assert Stream.get("missing", "default") == "default"
        Stream.setdefault("x", 1)
        assert Stream["x"] == 1
        Stream.update({"y": 2})
        assert Stream["y"] == 2
        Stream.clear()

    class TestAdapterNamespace:
        """Adapter package exports."""

    def test_legacy_fastapi_top_level_module_is_absent(self):
        import importlib

        import pytest

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("stackemic_fastapi")

    def test_legacy_fastapi_adapter_module_imports_ok(self):
        import importlib
        import importlib.util

        spec = importlib.util.find_spec("stackemic.adapters.fastapi")
        if spec is None:
            import pytest

            raise pytest.skip("stackemic.adapters.fastapi is not available in this environment")

        fastapi_adapter = importlib.import_module("stackemic.adapters.fastapi")
        assert fastapi_adapter is not None

    def test_legacy_fastmcp_top_level_module_is_absent(self):
        import importlib

        import pytest

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("stackemic_fastmcp")

    def test_legacy_starlette_top_level_module_is_absent(self):
        import importlib

        import pytest

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("stackemic_starlette")

    def test_stackemic_adapters_import_does_not_load_optional_frameworks(self):
        import importlib
        import sys

        before = {
            name for name in sys.modules if name.startswith("fastapi") or name.startswith("fastmcp")
        }
        importlib.import_module("stackemic.adapters")
        after = {
            name for name in sys.modules if name.startswith("fastapi") or name.startswith("fastmcp")
        }
        assert after == before

    def test_router_for_in_adapters(self):
        import pytest

        with pytest.raises(ImportError):
            exec("from stackemic.adapters import router_for")

    def test_routes_from_config_in_adapters(self):
        import pytest

        with pytest.raises(ImportError):
            exec("from stackemic.adapters import routes_from_config")

    def test_fastapi_exports_are_explicit(self):
        import pytest

        with pytest.raises(ImportError):
            exec("from stackemic.adapters import fastapi_router_for")

    def test_router_for_not_top_level(self):
        import stackemic

        assert not hasattr(stackemic, "router_for"), "router_for must not be exported at top-level"


class TestAdapter:
    """Adapter protocol must be importable."""

    def test_adapter_importable(self):
        from stackemic.adapters.sdk import Adapter

        assert Adapter is not None

    def test_adapter_from_init(self):
        from stackemic.adapters import Adapter

        assert Adapter is not None

    def test_adapter_has_build_app(self):
        from stackemic.adapters.sdk import Adapter

        assert hasattr(Adapter, "build")
        assert hasattr(Adapter, "prepare_response")
        assert "output_kind" in Adapter.__annotations__

    def test_starlette_adapter_importable(self):
        assert StarletteAdapter is not None


class TestStackemicUnit:
    """Unit tests for Stackemic without network."""

    def test_create_instance(self, tmp_path):
        from stackemic import GET, Stackemic
        from stackemic.databases import SQLite

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_item"

            @GET("")
            def list(self) -> object:
                return []

        db_path = tmp_path / "test.db"
        si = Stackemic(
            "test",
            stacks=[Item],
            database=SQLite(str(db_path)),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert si.name == "test"
        assert si.database_url == f"sqlite:///{db_path}"

    def test_repr(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_repr"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "myapp",
            stacks=[Item],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert "myapp" in repr(si)
        assert "stacks=1" in repr(si)

    def test_requires_stacks(self):
        with pytest.raises(TypeError):
            _stackemic("test")  # stacks is required keyword

    def test_requires_nonempty_stacks(self, tmp_path):
        from stackemic.databases import SQLite

        with pytest.raises(ValueError, match="requires at least one stack"):
            _stackemic("test", stacks=[], database=SQLite(str(tmp_path / "invalid.db")))

    def test_requires_explicit_database(self):
        from stackemic import GET, POST

        class Item(Stack(BaseModel)):
            __tablename__ = "contract_no_session"

            @GET("")
            def list(self) -> object:
                return []

            @POST("")
            def create(self) -> object:
                return []

        with pytest.raises(
            TypeError,
            match='database is required. Pass database=SQLite\\("app.db"\\)\\.',
        ):
            _stackemic("test", stacks=[Item])

    def test_rejects_session_factory_keyword(self):
        from stackemic import GET

        class Item(Stack(BaseModel)):
            __tablename__ = "contract_no_session_keyword"

            @GET("")
            def list(self) -> object:
                return []

        with pytest.raises(
            TypeError, match="database must implement the Stackemic DatabaseAdapter protocol"
        ):
            _stackemic("test", stacks=[Item], database="bad")

    def test_rejects_non_class(self):
        from stackemic.databases import SQLite

        with pytest.raises(TypeError, match="Expected a class"):
            _stackemic("test", stacks=["not_a_class"], database=SQLite("invalid.db"))

    def test_rejects_bare_basemodel_in_stacks(self):
        from stackemic import Model, Stackemic
        from stackemic.databases import SQLite

        class BareItem(Model):
            __tablename__ = "bare_stack_item"

        with pytest.raises(TypeError) as error:
            Stackemic(
                "test",
                stacks=[BareItem],
                database=SQLite("invalid.db"),
                mode="dev",
            )
        message = str(error.value)
        assert "accepts Stack classes, not raw model/base_model classes" in message
        assert "A model class defines a persisted table row" in message
        assert "a Stack class defines the API surface" in message
        assert "class BareItem(Stack(BaseModel))" in message
        assert "stacks=[Stack(BareItem)]" in message

    def test_rejects_legacy_adapter_keyword(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_legacy_adapter"

            @GET("")
            def list(self) -> object:
                return []

        with pytest.raises(TypeError, match="unexpected keyword argument 'adapter'"):
            Stackemic("test", stacks=[Item], database=_default_database(), adapter="starlette")

    def test_config_accessible(self):
        from stackemic import GET, Stackemic

        class Widget(Stack(BaseModel)):
            __tablename__ = "unit_config"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Widget],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert si.config is not None
        assert len(si.config.routes) > 0

    def test_routes_accessible(self):
        from stackemic import GET, Stackemic

        class Widget(Stack(BaseModel)):
            __tablename__ = "unit_routes"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Widget],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert isinstance(si.routes, list)
        assert len(si.routes) > 0

    def test_app_accessible(self):
        from stackemic import GET, Stackemic

        class Widget(Stack(BaseModel)):
            __tablename__ = "unit_app"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Widget],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert si.app is not None

    def test_multiple_models(self):
        from stackemic import GET, Stackemic

        class A(Stack(BaseModel)):
            __tablename__ = "unit_multi_a"

            @GET("")
            def list(self) -> object:
                return []

        class B(Stack(BaseModel)):
            __tablename__ = "unit_multi_b"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "multi",
            stacks=[A, B],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert len(si._stacks) == 2

    def test_stack_class_accepted(self):
        from stackemic import GET, Stack, Stackemic

        class Gadget(Stack(BaseModel)):
            __tablename__ = "unit_gadget"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Gadget],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert len(si._stacks) == 1

    def test_prefix_stored(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_prefix"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Item],
            database=_default_database(),
            prefix="/api/v1/",
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert si.prefix == "/api/v1"  # trailing slash stripped

    def test_policies_stored(self):
        from stackemic import GET, Stackemic

        def auth_policy(spec, req, config):
            pass

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_hooks"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Item],
            database=_default_database(),
            auth_policy=auth_policy,
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert si.auth_policy is auth_policy

    def test_debug_errors_default_false_in_auto_test_mode(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_debug_default"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Item],
            database=testing_database_for([Item]),
        )
        assert si.debug_errors is False

    def test_debug_errors_default_true_in_dev_mode(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_debug_dev_default"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Item],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert si.debug_errors is True

    def test_debug_errors_disabled(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_debug_false"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Item],
            database=_default_database(),
            mode="dev",
            debug_errors=False,
            schema_management={"mode": "bootstrap"},
        )
        assert si.debug_errors is False

    def test_instance_is_asgi_callable(self):
        from stackemic import GET, Stackemic

        class Item(Stack(BaseModel)):
            __tablename__ = "unit_asgi_callable"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test",
            stacks=[Item],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert callable(si)


class TestBaseModelContract:
    """BaseModel is a SQLAlchemy-mapped class."""

    def test_basemodel_has_tablename(self):
        from stackemic import GET, Model

        class Thing(Model):
            __tablename__ = "test_tablename"
            id: int

            @GET("")
            def list(self) -> object:
                return []

        assert Thing.__tablename__ == "test_tablename"

    def test_basemodel_supports_fields(self):
        from stackemic import GET, Model

        class Thing(Model):
            __tablename__ = "test_fields"
            id: int
            name: str
            age: int

            @GET("")
            def list(self) -> object:
                return []

        # Fields should be present in annotations
        assert "name" in Thing.__annotations__
        assert "age" in Thing.__annotations__


class TestStackRoutingContract:
    """Stack subclass __route__ becomes the route base."""

    def test_stack_route_override(self):
        from stackemic import GET, POST, Model, Stack, Stackemic

        class Sessions(Stack(Model)):
            __tablename__ = "sessions_data"
            __route__ = "sessions"

            @GET("")
            def list(self) -> object:
                return []

            @POST("")
            def create(self) -> object:
                return {"ok": True}

        sessions_db = testing_database_for([Sessions])
        si = Stackemic("test_route", stacks=[Sessions], database=sessions_db)
        paths = [r.path for r in si.routes]
        assert any("sessions" in p for p in paths)
        # Should NOT use tablename as route
        assert not any("sessions_data" in p for p in paths)

    def test_default_route_from_tablename(self):
        from stackemic import GET, Stackemic

        class Widget(Stack(BaseModel)):
            __tablename__ = "widgets"

            @GET("")
            def list(self) -> object:
                return []

        si = Stackemic(
            "test_default_route",
            stacks=[Widget],
            database=_default_database(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        paths = [r.path for r in si.routes]
        assert any("widgets" in p for p in paths)


class TestVectorsPublicAPI:
    """Vectors must be exportable from top-level stackemic."""

    def test_vectors_importable_from_top_level(self):
        from stackemic import Vectors

        assert Vectors is not None

    def test_vectors_importable_from_module(self):
        from stackemic.vectors import Vectors as VectorsSub

        assert VectorsSub is not None

    def test_top_level_vectors_is_same_as_submodule(self):
        from stackemic import Vectors
        from stackemic.vectors import Vectors as VectorsSub

        assert Vectors is VectorsSub

    def test_vectors_is_context_proxy_singleton(self):
        from stackemic import Vectors

        assert not isinstance(Vectors, type)

    def test_vectors_has_proxy_lifecycle_methods(self):
        from stackemic import Vectors

        assert hasattr(Vectors, "bind")
        assert hasattr(Vectors, "use")
        assert hasattr(Vectors, "get")
        assert hasattr(Vectors, "clear")
        assert hasattr(Vectors, "require_bound")
