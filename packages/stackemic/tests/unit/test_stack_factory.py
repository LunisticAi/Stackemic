"""Tests for Stack factory."""

import pytest

pytest.importorskip("stackemic.plugins.timestamps")

from stackemic.core.models.base import BaseModel
from stackemic.core.models.decorators import GET, POST
from stackemic.core.stacks.stack import Stack, get_surfaces, register
from stackemic.plugins.sdk import PluginContext, PluginContribution
from stackemic.plugins.timestamps import Timestamps


class TestStackFactory:
    """Test Stack factory function."""

    def test_create_stack(self):
        class User(BaseModel):
            __tablename__ = "sf_create_users"
            id: int
            name: str

        StackClass = Stack(User)
        assert StackClass is not None

    def test_stack_requires_models(self):
        with pytest.raises(TypeError, match="missing 1 required positional argument: 'primary'"):
            Stack()

    def test_stack_returns_fresh_class_per_call(self):
        class Item(BaseModel):
            __tablename__ = "factory_items"
            id: int
            name: str

        Stack1 = Stack(Item)
        Stack2 = Stack(Item)

        assert Stack1 is not Stack2

    def test_get_primary_basemodel(self):
        class User(BaseModel):
            __tablename__ = "sf_primary_users"
            id: int
            name: str

        class Profile(BaseModel):
            __tablename__ = "sf_primary_profiles"
            id: int
            bio: str

        StackClass = Stack(User, Profile)
        primary = StackClass.get_primary_basemodel()

        assert primary is User

    def test_get_models(self):
        class ModelA(BaseModel):
            __tablename__ = "sf_models_a"
            id: int

        class ModelB(BaseModel):
            __tablename__ = "sf_models_b"
            id: int

        StackClass = Stack(ModelA, ModelB)
        models = StackClass.get_models()

        assert len(models) == 2
        assert ModelA in models
        assert ModelB in models

    def test_get_injected_models(self):
        class Product(BaseModel):
            __tablename__ = "sf_injected_products"
            id: int

        StackClass = Stack(Product)
        injected = StackClass.get_injected_models()

        assert "Product" in injected
        assert injected["Product"] is Product


class TestStackConfig:
    """Test Stack configuration generation."""

    def test_get_config(self):
        class Order(BaseModel):
            __tablename__ = "sf_config_orders"
            id: int
            total: float

            @GET
            def list(self):
                return []

        StackClass = Stack(Order)
        config = StackClass.get_config()

        assert config is not None
        assert {spec.name for spec in config.models.values()} == {"Order"}
        assert len(config.routes) > 0
        model = next(iter(config.models.values()))
        assert all(route.owner_model_id == model.id for route in config.routes)

    def test_config_includes_routes(self):
        class Task(BaseModel):
            __tablename__ = "sf_route_tasks"
            id: int
            title: str

            @GET
            def list(self):
                return []

            @POST
            def create(self, title: str):
                pass

        StackClass = Stack(Task)
        config = StackClass.get_config()

        paths = [r.path for r in config.routes]
        assert any("/sf_route_tasks" in p for p in paths)

    def test_cached_template_returns_isolated_config_graphs(self):
        class Widget(BaseModel):
            __tablename__ = "sf_cached_widgets"
            id: int

        StackClass = Stack(Widget)
        config1 = StackClass.get_config()
        config2 = StackClass.get_config()

        assert config1 is not config2
        assert config1.to_dict() == config2.to_dict()
        config1.models.clear()
        assert config2.models

    def test_invalidate_cache(self):
        class Gadget(BaseModel):
            __tablename__ = "sf_cache_gadgets"
            id: int

        StackClass = Stack(Gadget)
        config1 = StackClass.get_config()
        StackClass.invalidate_cache()
        config2 = StackClass.get_config()

        assert config1 is not config2

    def test_compute_hash(self):
        class Entity(BaseModel):
            __tablename__ = "sf_hash_entities"
            id: int

        StackClass = Stack(Entity)
        hash_val = StackClass.compute_hash()

        assert isinstance(hash_val, str)
        assert len(hash_val) == 16  # SHA256 truncated


class TestSurfaceRegistration:
    """Surface registration is stack-local; global registry API is inert."""

    def test_register_is_noop_and_signature_lookup_is_empty(self):
        signature = ("module.Model",)

        class Surface:
            pass

        register(signature, Surface)
        assert get_surfaces(signature) == []

    def test_stack_surfaces_are_local_to_generated_class(self):
        class Base(BaseModel):
            __tablename__ = "sf_surface_base"
            id: int

        class CustomSurface:
            pass

        StackClass = Stack(Base)
        StackClass._surface_classes.append(CustomSurface)
        assert StackClass.get_surfaces() == [CustomSurface]

        AnotherStackClass = Stack(Base)
        assert AnotherStackClass.get_surfaces() == []


class TestMultipleModels:
    """Test Stack with multiple models."""

    def test_multiple_models_config(self):
        class Author(BaseModel):
            __tablename__ = "sf_authors"
            id: int
            name: str

            @GET
            def list(self):
                return []

        class Book(BaseModel):
            __tablename__ = "sf_books"
            id: int
            title: str

            @GET
            def list(self):
                return []

        StackClass = Stack(Author, Book)
        config = StackClass.get_config()

        assert {spec.name for spec in config.models.values()} == {"Author", "Book"}
        assert len(config.routes) >= 2

    def test_stack_spec_includes_all_models(self):
        class Parent(BaseModel):
            __tablename__ = "sf_parents"
            id: int

        class Child(BaseModel):
            __tablename__ = "sf_children"
            id: int

        StackClass = Stack(Parent, Child)
        config = StackClass.get_config()

        # Stack spec should exist
        assert len(config.stacks) > 0
        stack_spec = list(config.stacks.values())[0]
        assert "Parent" in stack_spec.models
        assert "Child" in stack_spec.models


class _TestRuntimePlugin:
    name = "test_runtime_plugin"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


class TestStackOrderedInputs:
    def test_stack_accepts_ordered_models_constellations_and_positional_plugins(self):
        from stackemic import Constellation

        class Project(BaseModel):
            __tablename__ = "ordered_project"

        class Workspace(BaseModel):
            __tablename__ = "ordered_workspace"

        class Comments(Constellation):
            __tablename__ = "{primary_table}_comments"

        StackClass = Stack(Project, Workspace, Comments, _TestRuntimePlugin(), Timestamps())

        assert StackClass.get_primary_basemodel() is Project
        assert Workspace in StackClass.get_models()
        assert Comments in StackClass.get_constellations()

    def test_stack_accepts_explicit_parents_constellations_and_plugins(self):
        from stackemic import Constellation

        class Project(BaseModel):
            __tablename__ = "kw_project"

        class Workspace(BaseModel):
            __tablename__ = "kw_workspace"

        class Comments(Constellation):
            __tablename__ = "{primary_table}_comments"

        StackClass = Stack(
            Project,
            parents=[Workspace],
            constellations=[Comments],
            plugins=[Timestamps()],
        )

        assert StackClass.get_primary_basemodel() is Project
        assert Workspace in StackClass.get_models()
        assert Comments in StackClass.get_constellations()

        config = StackClass.get_config()
        stack_spec = list(config.stacks.values())[0]
        assert "Comments" in stack_spec.constellations
        assert "timestamps" in stack_spec.plugins
        assert stack_spec.ingestions == ["Workspace", "Comments", "timestamps"]
        assert all(route.stack_scope_id for route in config.routes)

    def test_stack_rejects_constellation_as_primary(self):
        from stackemic import Constellation

        class Versioning(Constellation):
            __tablename__ = "{primary_table}_versions"

        with pytest.raises(TypeError):
            Stack(Versioning)

    def test_stack_rejects_model_plugins_keyword(self):
        class Project(BaseModel):
            __tablename__ = "keyword_reject_project"

        with pytest.raises(TypeError):
            Stack(Project, model_plugins=[Timestamps()])  # type: ignore[call-arg]

    def test_stack_rejects_invalid_plugins_entry(self):
        class Project(BaseModel):
            __tablename__ = "bad_plugin_project"

        with pytest.raises(TypeError, match="plugins\\[0\\]"):
            Stack(Project, plugins=["not-a-plugin"])

    def test_route_rate_limit_overrides_stack_default(self):
        from stackemic import GET
        from stackemic.plugins.ratelimit import RateLimit

        class Project(BaseModel):
            __tablename__ = "rate_override_project"

            @GET("list", rate_limit="5/min")
            def list(self):
                return []

        StackClass = Stack(Project, plugins=[RateLimit(default_limit="60/min")])

        class _App:
            policy_defaults = {}
            auth_policy = None
            rate_limit_policy = None
            _auth_runtime = None
            middlewares = []
            policy_plugins = []
            handler_wrappers = []
            _auth_runtimes = {}
            _auth_policies = {}
            _rate_limit_policies = {}

        StackClass._stack_policy_defaults = {"rate_limit": {"enabled": True, "limit": "60/min"}}
        route = next(
            r
            for r in StackClass.get_config().routes
            if r.owner == "Project" and r.method_name == "list"
        )
        assert route.options.policies["rate_limit"]["limit"] == "5/min"

    def test_model_rate_limit_overrides_stack_default(self):
        from stackemic import GET
        from stackemic.plugins.ratelimit import RateLimit

        class Project(BaseModel):
            __tablename__ = "rate_model_override_project"
            __rate_limit__ = "10/min"

            @GET("list")
            def list(self):
                return []

        StackClass = Stack(Project, plugins=[RateLimit(default_limit="60/min")])
        StackClass._stack_policy_defaults = {"rate_limit": {"enabled": True, "limit": "60/min"}}
        route = next(
            r
            for r in StackClass.get_config().routes
            if r.owner == "Project" and r.method_name == "list"
        )
        assert route.options.policies["rate_limit"]["limit"] == "10/min"
