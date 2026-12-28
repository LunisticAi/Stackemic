from __future__ import annotations

from stackemic import GET, POST, STREAM, BaseModel, Stack


def _route(config, method_name: str):
    return next(route for route in config.routes if route.method_name == method_name)


def test_authored_route_metadata_has_no_bulk_option():
    class Item(BaseModel):
        __tablename__ = "items_authored_route_metadata"

        @POST("")
        def create(self, name: str):
            return {"name": name}

    route = _route(Stack(Item).get_config(prefix="/api"), "create")

    assert "bulk" not in route.options.to_dict()


def test_stream_option_remains_on_authored_route():
    class Feed(BaseModel):
        __tablename__ = "feeds_explicit_stream"

        @STREAM
        @GET("events")
        def events(self):
            yield {"event": "ready"}

    metadata = Feed.get_config()["http_methods"]["events"]

    assert metadata["stream"] is True
    assert "bulk" not in metadata


def test_ordinary_decorator_options_still_serialize():
    class Report(BaseModel):
        __tablename__ = "reports_authored_route_options"

        @POST("create", cache_ttl=30, autostart="worker")
        def create(self, value: str):
            return value

    route = _route(Stack(Report).get_config(prefix="/api"), "create")
    options = route.options.to_dict()

    assert options["cache_ttl"] == 30
    assert options["autostart"] == ["worker"]
