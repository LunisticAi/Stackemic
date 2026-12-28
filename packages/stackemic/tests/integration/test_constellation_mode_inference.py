"""Authored-route projection coverage for Constellation endpoints."""

from __future__ import annotations

from stackemic import GET, POST, STREAM, BaseModel, Constellation, Stack


def test_constellation_authored_endpoint_produces_one_route():
    class User(BaseModel):
        __tablename__ = "constellation_authored_users"

        id: int

    class Versions(Constellation):
        __tablename__ = "{primary_table}_versions"

        id: int

        @STREAM
        @GET("events")
        def events(self):
            yield {"event": "ready"}

    config = Stack(User, Versions).get_config(prefix="/api")
    names = [route.method_name for route in config.routes]

    assert names.count("events") == 1
    assert "stream_events" not in names


def test_constellation_prefixed_authored_names_have_no_framework_semantics():
    class User(BaseModel):
        __tablename__ = "constellation_prefixed_users"

        id: int

    class Versions(Constellation):
        __tablename__ = "{primary_table}_versions"

        id: int

        @POST("create")
        def create(self, value: str):
            return value

        @POST("bulk_create")
        def bulk_create(self, items: list[str]):
            return items

        @POST("batch_create")
        def batch_create(self, items: list[str]):
            return items

        @STREAM
        @GET("stream_create")
        def stream_create(self):
            yield {"ok": True}

    config = Stack(User, Versions).get_config(prefix="/api")
    names = [route.method_name for route in config.routes]

    assert names.count("create") == 1
    assert names.count("bulk_create") == 1
    assert names.count("batch_create") == 1
    assert names.count("stream_create") == 1
    assert all(route.doc is None or "method_state" not in route.doc for route in config.routes)
