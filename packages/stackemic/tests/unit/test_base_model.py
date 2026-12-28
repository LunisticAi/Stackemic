"""Tests for BaseModel."""

from typing import List, Optional

import pytest
from stackemic import STREAM, BaseModel
from stackemic.core.contracts.typing import UnresolvedReturnAnnotation
from stackemic.core.models.decorators import GET, POST


class TestBaseModelBasics:
    """Test basic BaseModel functionality."""

    def test_simple_model(self):
        class User(BaseModel):
            __tablename__ = "bm_simple_users"
            id: int
            name: str
            email: str

        assert User.__tablename__ == "bm_simple_users"
        assert "name" in User.__fields__
        assert "email" in User.__fields__

    def test_optional_field(self):
        class Profile(BaseModel):
            __tablename__ = "bm_optional_profiles"
            id: int
            bio: Optional[str]

        field_info = Profile.__fields__.get("bio", {})
        assert field_info.get("nullable") is True

    def test_sqlalchemy_mapping(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from stackemic import Session

        class User(BaseModel):
            __tablename__ = "sql_users"
            id: int
            name: str

        engine = create_engine("sqlite://")
        User.__table__.metadata.create_all(engine)
        SessionLocal = sessionmaker(bind=engine)

        with SessionLocal() as db:
            with Session.use(db):
                Session.add(User(id=1, name="alice"))
                Session.commit()
                rows = Session.query(User).all()
                assert len(rows) == 1
                assert rows[0].name == "alice"

    def test_get_route_base_from_tablename(self):
        class Item(BaseModel):
            __tablename__ = "route_base_items"
            id: int

        assert Item.get_route_base() == "route_base_items"

    def test_get_route_base_from_route(self):
        class Item(BaseModel):
            __tablename__ = "route_override_items"
            id: int
            __route__ = "products"

        assert Item.get_route_base() == "products"

    def test_get_route_base_fallback(self):
        class RouteFallbackModel(BaseModel):
            pass

        assert RouteFallbackModel.get_route_base() == "routefallbackmodel"


class TestHTTPMethods:
    """Test HTTP method registration."""

    def test_get_decorator(self):
        class Items(BaseModel):
            __tablename__ = "list_route_items"
            id: int

            @GET
            def list(self):
                return []

        assert "list" in Items.__http_methods__
        method_info = Items.__http_methods__["list"]
        assert method_info["http_method"] == "GET"
        # Bare @GET stores route=None; Stack resolves to method name at build time
        assert method_info["route"] is None

    def test_post_decorator(self):
        class Items(BaseModel):
            __tablename__ = "create_route_items"
            id: int

            @POST
            def create(self, name: str):
                pass

        assert "create" in Items.__http_methods__
        method_info = Items.__http_methods__["create"]
        assert method_info["http_method"] == "POST"

    def test_custom_route(self):
        class Items(BaseModel):
            __tablename__ = "get_by_id_route_items"
            id: int

            @GET("/{id}")
            def get_by_id(self, id: int):
                pass

        method_info = Items.__http_methods__["get_by_id"]
        assert method_info["route"] == "/{id}"
        assert method_info["path_params"] == ["id"]

    def test_root_verb_convention(self):
        class Items(BaseModel):
            __tablename__ = "get_route_items"
            id: int

            def get(self):
                return []

        assert "get" in Items.__http_methods__
        method_info = Items.__http_methods__["get"]
        assert method_info["http_method"] == "GET"
        assert method_info["route"] == ""

    def test_method_with_stream(self):
        class Chat(BaseModel):
            __tablename__ = "bm_stream_chat"
            id: int

            @STREAM
            @POST()
            def stream(self):
                pass

        method_info = Chat.__http_methods__["stream"]
        assert method_info["stream"] is True

    def test_method_with_permissions(self):
        class Admin(BaseModel):
            __tablename__ = "bm_permission_admin"
            id: int

            @GET(permissions=["admin:read"])
            def dashboard(self):
                pass

        method_info = Admin.__http_methods__["dashboard"]
        assert method_info["policies"]["auth"]["permissions"] == ["admin:read"]


class TestTypeExtraction:
    """Test parameter type extraction."""

    def test_parameter_types(self):
        class Users(BaseModel):
            __tablename__ = "bm_param_users"
            id: int

            @POST
            def create(self, name: str, age: int):
                pass

        type_info = Users.__http_methods__["create"]["type_info"]
        assert "name" in type_info["parameters"]
        assert "age" in type_info["parameters"]
        assert type_info["parameters"]["name"] is str
        assert type_info["parameters"]["age"] is int

    def test_return_type(self):
        class Users(BaseModel):
            __tablename__ = "bm_return_users"
            id: int

            @GET
            def list(self) -> List[dict]:
                return []

        type_info = Users.__http_methods__["list"]["type_info"]
        assert type_info["return_type"] is not None

    def test_unresolved_return_does_not_downgrade_nullable_request_parameter(self):
        class Nodes(BaseModel):
            __tablename__ = "nullable_type_info_nodes"
            id: int

            @POST
            def move(
                self,
                dst_parent_id: "str | None" = None,
            ) -> "MissingMoveResult":  # noqa: F821 - intentional unresolved sibling
                return None

        type_info = Nodes.__http_methods__["move"]["type_info"]

        assert type_info["parameters"]["dst_parent_id"] == str | None
        assert isinstance(type_info["return_type"], UnresolvedReturnAnnotation)

    def test_self_parameter_required(self):
        """Context-style endpoints require an explicit self context argument."""

        class ContextModel(BaseModel):
            __tablename__ = "context_model"
            id: int

            @GET
            def method(self):
                return {"ok": True}

        handler = ContextModel.__http_methods__["method"]["original_method"]
        with pytest.raises(TypeError):
            handler()
        assert handler(object()) == {"ok": True}

        type_info = ContextModel.__http_methods__["method"]["type_info"]
        assert "self" not in type_info["parameters"]

    def test_cls_parameter_rejected(self):
        """`cls` in endpoint signatures is disallowed under the context-style contract."""
        with pytest.raises(TypeError, match="must not declare `cls`"):

            class ClsModel(BaseModel):
                __tablename__ = "cls_model"
                id: int

                @GET
                def method(self, cls, name: str):
                    return {"name": name}

    def test_static_endpoint_no_warning(self):
        """Static-style endpoints should not trigger warnings at any stage."""
        import warnings as _warnings

        with _warnings.catch_warnings(record=True) as w:
            _warnings.simplefilter("always")

            class StaticModel(BaseModel):
                __tablename__ = "bm_static"
                id: int

                @GET
                def method(self):
                    return []

            # No warnings at class definition
            StaticModel.get_config()
            # No warnings at config/build time either
            binding_warnings = [x for x in w if "Auto-adapting" in str(x.message)]
            assert len(binding_warnings) == 0


class TestGetConfig:
    """Test get_config() method."""

    def test_basic_config(self):
        class Product(BaseModel):
            __tablename__ = "bm_config_products"
            id: int
            name: str
            price: float

            @GET
            def list(self):
                return []

        config = Product.get_config()

        assert config["model_name"] == "Product"
        assert config["table_name"] == "bm_config_products"
        assert "name" in config["fields"]
        assert "price" in config["fields"]
        assert "list" in config["http_methods"]

    def test_config_has_route_base(self):
        class Items(BaseModel):
            __tablename__ = "config_route_items"
            id: int
            __route__ = "products"

        config = Items.get_config()
        assert config["route_base"] == "products"


class TestModelSpec:
    """Test get_model_spec() method."""

    def test_basic_spec(self):
        class Order(BaseModel):
            __tablename__ = "bm_spec_orders"
            id: int
            total: float
            status: str

        spec = Order.get_model_spec()

        assert spec.name == "Order"
        assert spec.tablename == "bm_spec_orders"
        assert [field.name for field in spec.fields] == [
            "id",
            "created_at",
            "updated_at",
            "total",
            "status",
        ]


class TestFieldExtraction:
    """Test field extraction from annotations."""

    def test_basic_types(self):
        class Model(BaseModel):
            __tablename__ = "bm_basic_types"
            id: int
            name: str
            count: int
            active: bool

        assert Model.__fields__["name"]["python_type"] is str
        assert Model.__fields__["count"]["python_type"] is int
        assert Model.__fields__["active"]["python_type"] is bool

    def test_optional_detection(self):
        class Model(BaseModel):
            __tablename__ = "bm_optional_detection"
            id: int
            required: str
            optional: Optional[str]

        assert Model.__fields__["required"]["nullable"] is False
        assert Model.__fields__["optional"]["nullable"] is True

    def test_private_fields_ignored(self):
        class Model(BaseModel):
            __tablename__ = "bm_private_fields"
            id: int
            public: str
            _private: str

        assert "public" in Model.__fields__
        assert "_private" not in Model.__fields__


class TestRawFields:
    """Test raw field extraction for ORM."""

    def test_raw_fields_extracted(self):
        class Model(BaseModel):
            __tablename__ = "bm_raw_fields"
            id: int
            name: str

        assert "id" in Model.__raw_fields__
        assert "name" in Model.__raw_fields__
        assert Model.__raw_fields__["id"]["primary_key"] is False
        assert Model.__raw_fields__["name"]["primary_key"] is False


class TestEndpointBindingPolicy:
    """Test strict context-style endpoint binding policy."""

    def _context_for(self, model: type[BaseModel], method_name: str):
        from stackemic.core.context.endpoint import EndpointContext
        from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo

        return EndpointContext(
            app=None,
            request=None,
            route_spec=RouteSpec(
                id=f"{model.__name__}:{method_name}",
                owner=model.__name__,
                path=f"/{model.__name__.lower()}/{method_name}",
                http_method="GET",
                method_name=method_name,
                type_info=TypeInfo(),
                options=RouteOptions(),
                handler=model.__http_methods__[method_name]["original_method"],
            ),
        )

    def test_self_endpoint_requires_context_argument(self):
        class M(BaseModel):
            __tablename__ = "bind_test_1"
            id: int

            @GET("")
            def list_items(self):
                return [1, 2, 3]

        handler = M.__http_methods__["list_items"]["original_method"]
        with pytest.raises(TypeError):
            handler()
        assert handler(object()) == [1, 2, 3]

    def test_class_endpoint_call_uses_active_endpoint_context(self):
        from stackemic.core.context.endpoint import (
            clear_current_endpoint_context,
            set_current_endpoint_context,
        )

        class M(BaseModel):
            __tablename__ = "class_call_bind_test"
            id: int

            @GET("")
            def list_items(self):
                return [type(self).__name__]

        with pytest.raises(RuntimeError, match="active endpoint context"):
            M.list_items()

        set_current_endpoint_context(self._context_for(M, "list_items"))
        try:
            assert M.list_items() == ["EndpointContext"]
        finally:
            clear_current_endpoint_context()

    async def test_async_class_endpoint_call_uses_active_endpoint_context(self):
        from stackemic.core.context.endpoint import (
            clear_current_endpoint_context,
            set_current_endpoint_context,
        )

        class M(BaseModel):
            __tablename__ = "async_class_call_bind_test"
            id: int

            @GET("")
            async def list_items(self, marker: str):
                return [type(self).__name__, marker]

        set_current_endpoint_context(self._context_for(M, "list_items"))
        try:
            assert await M.list_items(marker="ok") == ["EndpointContext", "ok"]
        finally:
            clear_current_endpoint_context()

    def test_self_endpoint_with_params_requires_context_argument(self):
        class M(BaseModel):
            __tablename__ = "bind_test_2"
            id: int

            @POST("")
            def create(self, name: str, email: str):
                return {"name": name, "email": email}

        handler = M.__http_methods__["create"]["original_method"]
        with pytest.raises(TypeError):
            handler(name="Alice", email="a@b.com")
        result = handler(object(), name="Alice", email="a@b.com")
        assert result == {"name": "Alice", "email": "a@b.com"}

    def test_no_auto_adapt_warning_at_class_definition(self):
        import warnings as _warnings

        with _warnings.catch_warnings(record=True) as w:
            _warnings.simplefilter("always")

            class M(BaseModel):
                __tablename__ = "bind_no_warn_def"
                id: int

                @GET
                def check(self):
                    return True

            binding_warnings = [x for x in w if "Auto-adapting" in str(x.message)]
            assert len(binding_warnings) == 0

    def test_no_auto_adapt_warning_at_config_time(self, caplog):
        import warnings as _warnings

        class M(BaseModel):
            __tablename__ = "bind_log_test"
            id: int

            @GET
            def check(self):
                return True

        with _warnings.catch_warnings(record=True) as w:
            _warnings.simplefilter("always")
            with caplog.at_level("WARNING", logger="stackemic"):
                M.get_config()

            binding_warnings = [x for x in w if "Auto-adapting" in str(x.message)]
            assert len(binding_warnings) == 0

        assert not any("Auto-adapting" in r.message for r in caplog.records)

    def test_root_verb_requires_context_argument(self):
        class M(BaseModel):
            __tablename__ = "root_verb_self"
            id: int

            def get(self):
                return []

        handler = M.__http_methods__["get"]["original_method"]
        with pytest.raises(TypeError):
            handler()
        assert handler(object()) == []
        type_info = M.__http_methods__["get"]["type_info"]
        assert "self" not in type_info["parameters"]

    def test_configgraph_excludes_self(self):
        """ConfigGraph RouteSpec.type_info.parameters must not contain self."""
        from stackemic import Stack

        class M(BaseModel):
            __tablename__ = "cg_self_test"
            id: int

            @GET("")
            def items(self):
                return []

        S = Stack(M)
        config = S.get_config()
        for route in config.routes:
            assert "self" not in route.type_info.parameters

    def test_handler_in_configgraph_requires_context_argument(self):
        from stackemic import Stack

        class M(BaseModel):
            __tablename__ = "cg_handler_test"
            id: int

            @GET("")
            def data(self):
                return {"data": True}

        S = Stack(M)
        config = S.get_config()
        route = config.routes[0]
        with pytest.raises(TypeError):
            route.handler()
        result = route.handler(object())
        assert result == {"data": True}

    def test_stack_get_config_has_no_auto_adapt_warning(self):
        import warnings as _warnings

        from stackemic import Stack

        class M(BaseModel):
            __tablename__ = "stack_warn_test"
            id: int

            @GET("")
            def items(self):
                return []

        # No warnings at class definition
        with _warnings.catch_warnings(record=True) as w_def:
            _warnings.simplefilter("always")
            pass  # class already defined above
        def_warnings = [x for x in w_def if "Auto-adapting" in str(x.message)]
        assert len(def_warnings) == 0

        # Warnings fire through Stack.get_config()
        S = Stack(M)
        with _warnings.catch_warnings(record=True) as w_build:
            _warnings.simplefilter("always")
            S.get_config()
            build_warnings = [x for x in w_build if "Auto-adapting" in str(x.message)]
            assert len(build_warnings) == 0
