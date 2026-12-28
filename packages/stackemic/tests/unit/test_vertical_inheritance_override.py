from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack


def test_vertical_inheritance_route_contract_prefers_subclass_methods():
    class Root(BaseModel):
        __tablename__ = "root_vertical"

        @GET("base")
        def base(self):
            return {"owner": "root"}

        @GET("shared")
        def shared(self):
            return {"owner": "root"}

    class CustomRoot(Root):
        __tablename__ = "custom_root_vertical"

        @GET("extra")
        def extra(self):
            return {"owner": "custom"}

        @GET("shared")
        def shared(self):
            return {"owner": "custom"}

    stack = Stack(CustomRoot)
    config = stack.get_config(prefix="/api")

    route_owners = {route.method_name: route.owner for route in config.routes}
    assert route_owners["base"] == "CustomRoot"
    assert route_owners["shared"] == "CustomRoot"
    assert route_owners["extra"] == "CustomRoot"
    assert "id" in CustomRoot.__fields__

    shared_route = next(route for route in config.routes if route.method_name == "shared")
    assert shared_route.doc
    assert "method_state" not in shared_route.doc


def test_vertical_inheritance_rejects_unsupported_stack_endpoint_descriptor():
    class Root(BaseModel):
        __tablename__ = "descriptor_stack_root"

        @GET("list")
        def list(self):
            return {"owner": "root"}

    CustomStack = Stack(Root)

    with pytest.raises(TypeError, match="unsupported descriptor"):

        class InvalidStack(CustomStack):
            __route__ = "invalid"

            @GET("bad")
            @staticmethod
            def bad(self):  # noqa: B018
                return {"owner": "bad"}
