"""Tests for Constellation composition."""

import pytest
from stackemic import GET, POST, BaseModel, Constellation, Stack
from stackemic.plugins.auth.models import BaseAPIKey, BaseUser, BaseUserRole


class TestConstellationTemplates:
    """Test Constellation template resolution."""

    def test_concrete_constellation_subclass_is_mapped(self):
        """Concrete Constellation subclasses must not inherit abstract status."""

        class User(BaseModel):
            __tablename__ = "cst_mapped_users"

        class Versioning(Constellation):
            __tablename__ = "{primary}_mapped_versions"

        Versioning.resolve_templates(User)

        assert hasattr(Versioning, "__table__")

    def test_resolve_primary_template(self):
        """Template {primary} should resolve to model name."""

        class User(BaseModel):
            __tablename__ = "cst_primary_users"

        class Versioning(Constellation):
            __tablename__ = "{primary}_cst_primary_versions"

        Versioning.resolve_templates(User)

        assert Versioning.get_tablename() == "user_cst_primary_versions"

    def test_resolve_primary_table_template(self):
        """Template {primary_table} should resolve to model tablename."""

        class User(BaseModel):
            __tablename__ = "cst_table_users"

        class Audit(Constellation):
            __tablename__ = "{primary_table}_audit"

        Audit.resolve_templates(User)

        assert Audit.get_tablename() == "cst_table_users_audit"

    def test_resolve_both_templates(self):
        """Multiple templates should all resolve."""

        class Product(BaseModel):
            __tablename__ = "cst_both_products"

        class Tags(Constellation):
            __tablename__ = "{primary}_{primary_table}_tags"

        Tags.resolve_templates(Product)

        assert Tags.get_tablename() == "product_cst_both_products_tags"

    def test_get_primary_after_resolve(self):
        """get_primary should return the resolved model."""

        class Order(BaseModel):
            __tablename__ = "cst_get_primary_orders"

        class History(Constellation):
            __tablename__ = "{primary}_cst_get_primary_history"

        History.resolve_templates(Order)

        assert History.get_primary() == Order

    def test_no_template_keeps_original(self):
        """Table name without template should be unchanged."""

        class User(BaseModel):
            __tablename__ = "cst_static_users"

        class StaticTable(Constellation):
            __tablename__ = "cst_static_table"

        StaticTable.resolve_templates(User)

        assert StaticTable.get_tablename() == "cst_static_table"

    def test_get_tablename_before_resolve(self):
        """get_tablename should work before resolve (unresolved template)."""

        class UnresolvedData(Constellation):
            __tablename__ = "{primary}_cst_unresolved_data"

        # Before resolve, returns the template as-is
        assert UnresolvedData.get_tablename() == "{primary}_cst_unresolved_data"

    def test_resolve_main_template(self):
        """Template {main} should resolve to model name (alias for {primary})."""

        class User(BaseModel):
            __tablename__ = "cst_main_users"

        class DataStore(Constellation):
            __tablename__ = "{main}_cst_main_data"

        DataStore.resolve_templates(User)

        assert DataStore.get_tablename() == "user_cst_main_data"

    def test_resolve_primary_name_template(self):
        """Template {primary_name} should resolve to model class name."""

        class User(BaseModel):
            __tablename__ = "cst_name_users"

        class Metadata(Constellation):
            __tablename__ = "{primary_name}_cst_metadata"

        Metadata.resolve_templates(User)

        assert Metadata.get_tablename() == "User_cst_metadata"


class TestConstellationStackIngestion:
    """Test Constellation ingestion into Stack."""

    def test_stack_separates_models_and_constellations(self):
        """Stack should separate regular models from Constellations."""

        class User(BaseModel):
            __tablename__ = "cst_separate_users"

            name: str

        class Versioning(Constellation):
            __tablename__ = "{primary_table}_versions"

            version: int

        MyStack = Stack(User, Versioning)

        # get_models returns only regular models
        assert len(MyStack.get_models()) == 1
        assert MyStack.get_models()[0] is User

        # get_constellations returns only Constellations.
        assert len(MyStack.get_constellations()) == 1
        assert MyStack.get_constellations()[0] is Versioning

    def test_stack_resolves_constellation_templates(self):
        """Stack should resolve Constellation templates against primary model."""

        class Product(BaseModel):
            __tablename__ = "cst_ingest_products"

            name: str

        class History(Constellation):
            __tablename__ = "{primary}_cst_ingest_history"

        Stack(Product, History)

        # Template should be resolved
        assert History.get_tablename() == "product_cst_ingest_history"

    def test_stack_config_includes_constellation_models(self):
        """ConfigGraph should include Constellation models."""

        class Order(BaseModel):
            __tablename__ = "cst_config_orders"

            amount: float

        class Audit(Constellation):
            __tablename__ = "{primary_table}_audit"

        with pytest.warns(
            UserWarning,
            match="namespace alias 'audit' is reserved; using 'audit_model' instead.",
        ):
            MyStack = Stack(
                Order,
                Audit,
                namespace_collision_policy="fallback",
            )
        config = MyStack.get_config()

        # Both regular model and Constellation should be in models.
        model_names = [m.name for m in config.models.values()]
        assert "Order" in model_names
        assert "Audit" in model_names

    def test_stack_config_includes_constellation_routes(self):
        """ConfigGraph should include routes from Constellations."""

        class User(BaseModel):
            __tablename__ = "cst_route_users"

            name: str

            @GET("")
            def list_users(self):
                return []

        class Versioning(Constellation):
            __tablename__ = "{primary}_cst_route_versions"

            @GET("")
            def list_versions(self):
                return []

        MyStack = Stack(User, Versioning)
        config = MyStack.get_config()

        # Should have routes from both model and Constellation.
        route_paths = [r.path for r in config.routes]
        assert "/cst_route_users" in route_paths
        assert "/user_cst_route_versions" in route_paths

    def test_stack_spec_includes_plugins_list(self):
        """StackSpec should separate constellations and runtime/model plugins."""

        class Item(BaseModel):
            __tablename__ = "constellation_items"

        class CacheState(Constellation):
            __tablename__ = "{primary_table}_cache"

        MyStack = Stack(Item, CacheState)
        config = MyStack.get_config()

        stack_spec = list(config.stacks.values())[0]
        assert "Item" in stack_spec.models
        assert "CacheState" in stack_spec.constellations
        assert "CacheState" not in stack_spec.plugins

    def test_stack_primary_is_first_regular_model(self):
        """Stack should fail fast when primary is not a model."""

        class User(BaseModel):
            __tablename__ = "cst_first_users"

        class Profile(BaseModel):
            __tablename__ = "cst_first_profiles"

        class Versioning(Constellation):
            __tablename__ = "{primary_table}_versions"

        with pytest.raises(TypeError):
            Stack(Versioning, User, Profile)

    def test_constellation_endpoint_registers_only_authored_route(self):
        class User(BaseModel):
            __tablename__ = "constellation_mode_user"

            name: str

        class SearchIndex(Constellation):
            __tablename__ = "{primary_table}_search"

            @POST("resolve")
            def resolve(self, name):
                return {"name": name}

        MyStack = Stack(User, SearchIndex)
        config = MyStack.get_config(prefix="/api")
        constellation_routes = [
            route.method_name for route in config.routes if route.owner == "SearchIndex"
        ]

        assert constellation_routes == ["resolve"]


class TestConstellationNamespaces:
    """Test namespace access for composed models and Constellations."""

    def test_stack_registers_constellation_namespace_on_primary_model(self):
        class User(BaseModel):
            __tablename__ = "constellation_namespace_users"

        class Versions(Constellation):
            __tablename__ = "{primary_table}_versions"

            @GET("current/{user_id}")
            def get_current_version(self, user_id):
                return {"user_id": user_id, "version": 1}

        Stack(User, Versions)

        namespaces = User.get_model_namespaces()
        assert "versions" in namespaces
        assert namespaces["versions"] is Versions

    def test_namespace_endpoint_call_without_context_fails_fast(self):
        class User(BaseModel):
            __tablename__ = "constellation_namespace_no_context_users"

        class Versions(Constellation):
            __tablename__ = "{primary_table}_versions"

            @GET("current/{user_id}")
            def get_current_version(self, user_id):
                return {"user_id": user_id}

        Stack(User, Versions)

        with pytest.raises(RuntimeError, match="requires an active endpoint context"):
            User.versions.get_current_version(user_id="u-1")

    def test_namespace_collision_uses_fallback_alias(self):
        class User(BaseModel):
            __tablename__ = "constellation_namespace_collision_users"

            @GET("versions")
            def versions(self):
                return {"ok": True}

        class Versions(Constellation):
            __tablename__ = "{primary_table}_versions"

            @GET("current")
            def current(self):
                return {"ok": True}

        with pytest.warns(UserWarning, match="namespace alias 'versions' already exists"):
            Stack(
                User,
                Versions,
                namespace_collision_policy="fallback",
            )

        namespaces = User.get_model_namespaces()
        assert "versions_ns" in namespaces
        assert namespaces["versions_ns"] is Versions

    def test_namespace_reserved_alias_falls_back_to_audit_model(self):
        class User(BaseModel):
            __tablename__ = "constellation_namespace_reserved_users"

        class Audit(Constellation):
            __tablename__ = "{primary_table}_audit"

            @GET("current")
            def current(self):
                return {"ok": True}

        with pytest.warns(
            UserWarning,
            match="namespace alias 'audit' is reserved; using 'audit_model' instead.",
        ):
            Stack(
                User,
                Audit,
                namespace_collision_policy="fallback",
            )

        namespaces = User.get_model_namespaces()
        assert "audit_model" in namespaces
        assert namespaces["audit_model"] is Audit
        assert "audit" not in namespaces

    def test_namespace_collision_without_override_fails_closed(self):
        class User(BaseModel):
            __tablename__ = "constellation_namespace_collision_default"

            @GET("versions")
            def versions(self):
                return {"ok": True}

        class Versions(Constellation):
            __tablename__ = "{primary_table}_versions"

            @GET("current")
            def current(self):
                return {"ok": True}

        with pytest.raises(RuntimeError, match="namespace alias 'versions'"):
            Stack(User, Versions)


def test_abstract_auth_bases_do_not_create_tables():
    assert not hasattr(BaseUser, "__table__")
    assert not hasattr(BaseUserRole, "__table__")
    assert not hasattr(BaseAPIKey, "__table__")


def test_concrete_constellation_without_local_id_inherits_default_identity():
    class GoodConstellation(Constellation):
        __tablename__ = "{primary}_cst_good"

    assert "id" in GoodConstellation.__fields__
