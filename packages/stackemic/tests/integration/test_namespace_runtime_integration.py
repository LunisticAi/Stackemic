"""Integration tests for model namespace runtime dispatch."""

from __future__ import annotations

import pytest

pytest.importorskip("starlette")

from stackemic import GET, POST, BaseModel, Constellation, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app


def test_constellation_namespace_dispatch_inside_endpoint():
    class User(BaseModel):
        __tablename__ = "namespace_runtime_users"

        id: int

        @GET("version/{user_id}")
        def version(self, user_id):
            return User.versions.get_current_version(user_id=user_id)

    class Versions(Constellation):
        __tablename__ = "{primary_table}_versions"

        id: int

        @GET("current/{user_id}")
        def get_current_version(self, user_id):
            return {"user_id": user_id, "version": "v1"}

    UserStack = Stack(User, Versions)
    app = make_public_app("namespace-runtime-plugin", stacks=[UserStack])
    client = TestClient(app.app)

    response = client.get("/namespace_runtime_users/version/u-1")
    assert response.status_code == 200
    assert response.json() == {"user_id": "u-1", "version": "v1"}


def test_namespace_template_resolution_in_hybrid_stack():
    class User(BaseModel):
        __tablename__ = "namespace_hybrid_user"

        id: int
        name: str

    class Profile(BaseModel):
        __tablename__ = "namespace_hybrid_profile"

        id: int
        display_name: str

    class UserExtension(Constellation):
        __tablename__ = "{primary}_{primary_table}_plugin"

        id: int

        @POST("lookup")
        def lookup(self, value: str):
            return {"value": value}

    table = "user_namespace_hybrid_user_plugin"

    app = make_public_app(
        "namespace-hybrid-templates",
        stacks=[Stack(User, Profile, UserExtension)],
        prefix="/api",
    )
    client = TestClient(app.app)

    single = client.post(f"/api/{table}/lookup", json={"value": "u-1"})
    assert single.status_code == 201
    assert single.json() == {"value": "u-1"}


def test_regular_model_namespace_dispatch_inside_endpoint():
    class User(BaseModel):
        __tablename__ = "namespace_runtime_regular_users"

        id: int

        @GET("open_count/{user_id}")
        def open_count(self, user_id):
            items = User.ticket.list_open(user_id=user_id)
            return {"count": len(items)}

    class Ticket(BaseModel):
        __tablename__ = "namespace_runtime_regular_tickets"

        id: int

        @GET("list_open/{user_id}")
        def list_open(self, user_id):
            return [
                {"id": 1, "user_id": user_id},
                {"id": 2, "user_id": user_id},
            ]

    UserStack = Stack(User, Ticket)
    app = make_public_app("namespace-runtime-regular", stacks=[UserStack])
    client = TestClient(app.app)

    response = client.get("/namespace_runtime_regular_users/open_count/u-2")
    assert response.status_code == 200
    assert response.json() == {"count": 2}


def test_stack_interface_tree_dispatch_inside_endpoint():
    class User(BaseModel):
        __tablename__ = "stack_interface_runtime_users"

        id: int

        @GET("by_id/{user_id}")
        def by_id(self, user_id):
            return {"id": user_id}

        @GET("via_client/{user_id}")
        def via_client(self, user_id):
            Client = Stack(User, Versions)
            client = Client()

            user = client.by_id(user_id=user_id)
            version = client.versions.get_current_version(user_id=user_id)
            return {
                "id": user["id"],
                "version": version["version"],
            }

    class Versions(Constellation):
        __tablename__ = "{primary_table}_versions"

        id: int

        @GET("current/{user_id}")
        def get_current_version(self, user_id):
            return {"user_id": user_id, "version": "v2"}

    UserStack = Stack(User, Versions)
    app = make_public_app("stack-interface-runtime", stacks=[UserStack])
    client = TestClient(app.app)

    response = client.get("/stack_interface_runtime_users/via_client/u-9")
    assert response.status_code == 200
    assert response.json() == {"id": "u-9", "version": "v2"}
