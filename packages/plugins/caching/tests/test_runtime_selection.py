from __future__ import annotations

from types import SimpleNamespace

from stackemic import BaseModel, Stack, Stackemic
from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.plugins.caching import Cache, InMemoryCache
from stackemic.runtime.boot.app.applications import _clone_composed_plugin
from stackemic.tooling.testing import testing_database_for


class _Backend:
    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def get(self, key: str):
        return self.values.get(key)

    def set(self, key: str, value, **_kwargs):
        self.values[key] = value

    def delete(self, key: str):
        return self.values.pop(key, None) is not None

    def invalidate_tags(self, _tags):
        return 0

    def clear(self):
        self.values.clear()


def _bind_context(plugin_manager) -> None:
    set_current_endpoint_context(
        SimpleNamespace(
            app=SimpleNamespace(_plugin_manager=plugin_manager),
            route_spec=SimpleNamespace(stack_scope_id="stack_a"),
        )
    )


def test_disabled_bound_cache_runs_uncached() -> None:
    cache = Cache(backend=_Backend())
    _bind_context(SimpleNamespace(get_plugin=lambda _name, **_kwargs: None))
    calls = {"count": 0}

    @cache.cached()
    def value() -> int:
        calls["count"] += 1
        return calls["count"]

    try:
        assert value() == 1
        assert value() == 2
    finally:
        clear_current_endpoint_context()


def test_active_app_cache_is_used_by_standalone_decorator() -> None:
    cache = Cache(backend=_Backend())
    _bind_context(SimpleNamespace(get_plugin=lambda _name, **_kwargs: cache))
    calls = {"count": 0}

    @__import__("stackemic.plugins.caching", fromlist=["cached"]).cached()
    def value() -> int:
        calls["count"] += 1
        return calls["count"]

    try:
        assert value() == 1
        assert value() == 1
    finally:
        clear_current_endpoint_context()


def test_merge_clone_keeps_external_backend_but_not_plugin_instance() -> None:
    backend = _Backend()
    plugin = Cache(backend=backend)

    clone = _clone_composed_plugin(plugin, "child")

    assert clone is not plugin
    assert clone.backend is backend


class Todo(BaseModel):
    __tablename__ = "todos"
    __annotations__ = {"title": str}
    title = ""


class TodoStack(Stack(Todo)):
    pass


def _todo_app(tmp_path, cache: Cache) -> Stackemic:
    app = Stackemic(
        "cache-invalidation",
        stacks=[TodoStack],
        database=testing_database_for([TodoStack]),
        plugins=[cache],
        mode="dev",
        project_root=tmp_path,
    )
    return app


def test_a_committed_insert_invalidates_the_tag_of_its_table(tmp_path) -> None:
    cache = Cache(backend=InMemoryCache())
    app = _todo_app(tmp_path, cache)
    calls = {"count": 0}

    @cache.cached(tags={"todos"})
    def read() -> int:
        calls["count"] += 1
        return calls["count"]

    try:
        assert read() == 1
        assert read() == 1
        with app.database_runtime.session_local() as session:
            session.add(Todo(title="a"))
            session.commit()
        assert read() == 2
    finally:
        app.database_runtime.engine.dispose()


def test_invalidate_on_change_false_leaves_the_cache_alone(tmp_path) -> None:
    cache = Cache(backend=InMemoryCache(), invalidate_on_change=False)
    app = _todo_app(tmp_path, cache)
    calls = {"count": 0}

    @cache.cached(tags={"todos"})
    def read() -> int:
        calls["count"] += 1
        return calls["count"]

    try:
        assert read() == 1
        with app.database_runtime.session_local() as session:
            session.add(Todo(title="a"))
            session.commit()
        assert read() == 1
    finally:
        app.database_runtime.engine.dispose()
