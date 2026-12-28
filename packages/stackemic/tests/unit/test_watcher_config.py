"""Tests that normalized watcher metadata survives in config."""

import pytest
from stackemic import GET, POST, BaseModel
from stackemic.core.stacks.stack import Stack


class TestWatcherConfigPersistence:
    """Watcher metadata must survive in model get_config()["http_methods"]."""

    def test_watcher_string_normalizes_in_http_methods(self) -> None:
        class WatchedModel(BaseModel):
            __tablename__ = "watched"
            id: int

            @GET(watcher="file:///tmp/data.json")
            def list(self) -> list:
                return []

        http_methods = WatchedModel.get_config()["http_methods"]
        entry = http_methods.get("list", {})
        metadata = entry.get("metadata", {})
        assert metadata.get("watchers") == {"default": "file:///tmp/data.json"}

    def test_watchers_dict_preserved_in_http_methods(self) -> None:
        class MultiWatched(BaseModel):
            __tablename__ = "multiwatch"
            id: int

            @GET(watchers={"primary": "file:///tmp/a.json", "secondary": "file:///tmp/b.json"})
            def list(self) -> list:
                return []

        http_methods = MultiWatched.get_config()["http_methods"]
        entry = http_methods.get("list", {})
        metadata = entry.get("metadata", {})
        assert metadata.get("watchers") == {
            "primary": "file:///tmp/a.json",
            "secondary": "file:///tmp/b.json",
        }

    def test_no_watcher_returns_none(self) -> None:
        class PlainModel(BaseModel):
            __tablename__ = "plain"
            id: int

            @GET
            def list(self) -> list:
                return []

        http_methods = PlainModel.get_config()["http_methods"]
        entry = http_methods.get("list", {})
        metadata = entry.get("metadata", {})
        assert metadata.get("watchers") is None

    def test_watcher_on_non_get_method(self) -> None:
        class WatchCreate(BaseModel):
            __tablename__ = "watch_create"
            id: int

            @POST(watcher="file:///tmp/new.json")
            def create(self) -> dict:
                return {}

        http_methods = WatchCreate.get_config()["http_methods"]
        entry = http_methods.get("create", {})
        metadata = entry.get("metadata", {})
        assert metadata.get("watchers") == {"default": "file:///tmp/new.json"}

    def test_watcher_on_subclass_endpoint_preserved_in_stack_config(self) -> None:
        class WatchChild(BaseModel):
            __tablename__ = "watch_child"
            id: int

        class WatchStack(Stack(WatchChild)):
            @GET(watcher="file:///tmp/child.json")
            def custom(self) -> list:
                return []

        stack_config = WatchStack.get_config()
        route_specs = [r for r in stack_config.routes if r.method_name == "custom"]
        assert len(route_specs) == 1

    def test_watcher_and_watchers_mutually_exclusive(self) -> None:
        with pytest.raises(ValueError, match="Cannot supply both watcher and watchers"):

            @GET(watcher="file:///a.json", watchers={"alt": "file:///b.json"})
            def _(self) -> list:
                return []
