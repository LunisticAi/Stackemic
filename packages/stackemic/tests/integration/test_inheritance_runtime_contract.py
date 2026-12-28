"""Integration tests for model inheritance HTTP runtime contracts."""

from __future__ import annotations

import pytest

pytest.importorskip("starlette")

from stackemic import GET, BaseModel, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app


def test_inherited_parent_endpoint_is_callable_via_subclass_stack_route():
    class Parent(BaseModel):
        __tablename__ = "inherit_http_parent"

        @GET("status")
        def status(self) -> dict[str, object]:
            return {"owner": "parent"}

    class Child(Parent):
        __tablename__ = "inherit_http_child"

    assert "id" in Child.__fields__

    app = make_public_app(
        "inherit-http-parent",
        stacks=[Stack(Child)],
        prefix="/api",
    )
    response = TestClient(app.app).get("/api/inherit_http_child/status")

    assert response.status_code == 200
    assert response.json() == {"owner": "parent"}


def test_subclass_override_replaces_parent_endpoint_behavior():
    class Parent(BaseModel):
        __tablename__ = "inherit_http_override_parent"

        @GET("status")
        def status(self) -> dict[str, object]:
            return {"owner": "parent"}

    class Child(Parent):
        __tablename__ = "inherit_http_override_child"

        @GET("status")
        def status(self) -> dict[str, object]:
            return {"owner": "child"}

    app = make_public_app(
        "inherit-http-override",
        stacks=[Stack(Child)],
        prefix="/api",
    )
    response = TestClient(app.app).get("/api/inherit_http_override_child/status")

    assert response.status_code == 200
    assert response.json() == {"owner": "child"}


def test_inherited_and_local_stack_endpoints_coexist():
    class Parent(BaseModel):
        __tablename__ = "inherit_http_mixed_parent"

        @GET("base")
        def base(self) -> dict[str, object]:
            return {"name": "base"}

    class Child(Parent):
        __tablename__ = "inherit_http_mixed_child"

        @GET("extra")
        def extra(self) -> dict[str, object]:
            return {"name": "extra"}

    BaseStack = Stack(Child)

    class Api(BaseStack):
        @GET("local")
        def local(self) -> dict[str, object]:
            return {"name": "local"}

    client = TestClient(
        make_public_app(
            "inherit-http-mixed",
            stacks=[Api],
            prefix="/api",
        ).app
    )
    assert client.get("/api/inherit_http_mixed_child/base").json() == {"name": "base"}
    assert client.get("/api/inherit_http_mixed_child/extra").json() == {"name": "extra"}
    assert client.get("/api/inherit_http_mixed_child/local").json() == {"name": "local"}


def test_stack_endpoint_descriptor_style_is_rejected():
    class Parent(BaseModel):
        __tablename__ = "inherit_http_bad_parent"

        @GET("status")
        def status(self) -> dict[str, object]:
            return {"ok": True}

    BaseStack = Stack(Parent)

    with pytest.raises(TypeError, match="unsupported descriptor style for stack operations"):

        class InvalidApi(BaseStack):
            @GET("invalid")
            @staticmethod
            def invalid(self):
                return {"ok": True}
