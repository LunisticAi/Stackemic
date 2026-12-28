"""Unit tests for Stack interface method tree surface."""

from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Constellation, Stack


def test_stack_interface_exposes_primary_and_plugin_tree():
    class User(BaseModel):
        __tablename__ = "stack_interface_users"

        id: int

        @GET("by_id/{user_id}")
        def by_id(self, user_id):
            return {"id": user_id}

    class Versions(Constellation):
        __tablename__ = "{primary_table}_versions"

        id: int

        @GET("current/{user_id}")
        def get_current_version(self, user_id):
            return {"user_id": user_id, "version": 3}

    Client = Stack(User, Versions)
    client = Client()

    assert callable(client.by_id)
    assert hasattr(client, "versions")
    assert callable(client.versions.get_current_version)
    assert callable(client.versions_get_current_version)
    assert callable(client.version_get_current_version)


def test_stack_interface_requires_runtime_context_for_endpoint_dispatch():
    class User(BaseModel):
        __tablename__ = "stack_interface_context_users"

        id: int

        @GET("by_id/{user_id}")
        def by_id(self, user_id):
            return {"id": user_id}

    class Versions(Constellation):
        __tablename__ = "{primary_table}_versions"

        id: int

        @GET("current/{user_id}")
        def get_current_version(self, user_id):
            return {"user_id": user_id}

    Client = Stack(User, Versions)
    client = Client()

    with pytest.raises(RuntimeError, match="active endpoint context"):
        client.by_id(user_id="u-1")

    with pytest.raises(RuntimeError, match="active endpoint context"):
        client.versions.get_current_version(user_id="u-1")
