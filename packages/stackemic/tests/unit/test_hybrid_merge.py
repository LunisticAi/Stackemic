"""Tests for Hybrid merge functionality."""

import pytest
from stackemic import GET, POST, BaseModel, Hybrid, Stack


class TestHybridMerge:
    """Test Hybrid route merging uses http_method correctly."""

    def test_hybrid_merges_routes_from_multiple_stacks(self):
        """Hybrid should merge routes from all Stacks."""

        class User(BaseModel):
            __tablename__ = "hm_merge_users"
            id: int

            @GET("")
            def list(self):
                return []

        class Product(BaseModel):
            __tablename__ = "hm_merge_products"
            id: int

            @GET("")
            def list(self):
                return []

        UserStack = Stack(User)
        ProductStack = Stack(Product)

        AppStack = Hybrid(UserStack, ProductStack)
        config = AppStack.get_config()

        # Should have routes from both stacks
        paths = [r.path for r in config.routes]
        assert "/hm_merge_users" in paths
        assert "/hm_merge_products" in paths

    def test_hybrid_rejects_duplicate_stack_identities(self):
        """Hybrid should reject repeated model and route identities."""

        class Resource(BaseModel):
            __tablename__ = "resources"
            id: int

            @GET("")
            def list(self):
                return []

            @POST("")
            def create(self):
                return {}

        Stack1 = Stack(Resource)
        Stack2 = Stack(Resource)

        AppStack = Hybrid(Stack1, Stack2)

        with pytest.raises(ValueError, match="Duplicate model identity"):
            AppStack.get_config()

    def test_hybrid_preserves_route_spec_attributes(self):
        """Hybrid should preserve all RouteSpec attributes."""

        class Item(BaseModel):
            __tablename__ = "hybrid_items"
            id: int

            @GET("", permissions=["read"])
            def list(self):
                return []

        ItemStack = Stack(Item)
        AppStack = Hybrid(ItemStack)
        config = AppStack.get_config()

        route = [r for r in config.routes if "/hybrid_items" in r.path][0]
        assert route.http_method == "GET"
        assert route.permissions == ["read"]

    def test_hybrid_get_models_returns_all_models(self):
        """Hybrid should return all models from all Stacks."""

        class User(BaseModel):
            __tablename__ = "hm_models_users"
            id: int

        class Product(BaseModel):
            __tablename__ = "hm_models_products"
            id: int

        UserStack = Stack(User)
        ProductStack = Stack(Product)
        AppStack = Hybrid(UserStack, ProductStack)

        models = AppStack.get_models()
        model_names = [m.__name__ for m in models]
        assert "User" in model_names
        assert "Product" in model_names

    def test_hybrid_get_primary_returns_first_model(self):
        """Hybrid primary should be the first model of first Stack."""

        class User(BaseModel):
            __tablename__ = "hm_primary_users"
            id: int

        class Product(BaseModel):
            __tablename__ = "hm_primary_products"
            id: int

        UserStack = Stack(User)
        ProductStack = Stack(Product)
        AppStack = Hybrid(UserStack, ProductStack)

        primary = AppStack.get_primary_basemodel()
        assert primary.__name__ == "User"
