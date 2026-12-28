import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.context.values import Ctx
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.models.watch_targets import watcher_namespace_key, watcher_registry_key
from stackemic.runtime.boot.config.defaults import RouteWatcher
from stackemic.runtime.serve.execution.context import resolve_app_ctx
from stackemic.runtime.serve.execution.request import ExecutionRequest
from stackemic.runtime.serve.live.watchers import WatcherRegistry


class _WatcherManagedExecution:
    def __init__(self, app):
        self.app = app

    def dispatch_callable(self, call, payload, *, ctx=None):
        context = dict(ctx or {})
        owner = str(context.get("watcher_owner") or "Watcher")
        method_name = str(context.get("watcher_method") or getattr(call, "__name__", "call"))
        route_spec = RouteSpec(
            id=f"{owner}:{method_name}",
            owner=owner,
            path=f"/__watchers__/{owner}/{method_name}",
            http_method="PRIVATE",
            method_name=method_name,
            handler=call,
            type_info=TypeInfo(),
            options=RouteOptions(),
            watchers=dict(context.get("watchers") or {}),
        )
        endpoint_context = EndpointContext(
            app=self.app,
            request=None,
            route_spec=route_spec,
            _ctx=Ctx(context),
        )
        return call(endpoint_context, **dict(payload))


def _spec(
    method_name,
    watchers,
    handler=None,
    *,
    owner="_WatchedModel",
    application_id=None,
):
    return SimpleNamespace(
        owner=owner,
        owner_model_id=f"global:tests.{owner}",
        method_name=method_name,
        handler=handler,
        watchers=dict(watchers),
        application_id=application_id,
    )


def _app(tmp_path, *, routes=(), privates=(), managed=None):
    app = SimpleNamespace(
        project_root=tmp_path,
        ctx={},
        session_factory=None,
        config=SimpleNamespace(iter_routes=lambda: iter(tuple(routes))),
    )
    app._managed_execution = managed if managed is not None else _WatcherManagedExecution(app)
    app._managed_execution.private_registry = SimpleNamespace(all=lambda: tuple(privates))
    return app


def _key(spec, name="default"):
    return watcher_registry_key(spec.application_id, spec.owner_model_id, spec.method_name, name)


def _install(app):
    contribution = RouteWatcher().build(None)  # type: ignore[arg-type]
    contribution.runtime_initializers[0](app, SimpleNamespace())
    return contribution, app._watcher_registry


def _resolve_ctx(app, route_spec: RouteSpec | None = None):
    route = route_spec or RouteSpec(
        id="Test:GET:/test",
        owner="Test",
        path="/test",
        http_method="GET",
        method_name="test",
        type_info=TypeInfo(),
        options=RouteOptions(),
    )
    return resolve_app_ctx(
        app=app,
        execution_request=ExecutionRequest(
            route_spec=route,
            payload={},
            transport_request=None,
        ),
        route_spec=route,
    )


def test_route_watcher_registers_endpoint_watchers_relative_to_project_root(tmp_path) -> None:
    (tmp_path / "config.json").write_text('{"ok": true}', encoding="utf-8")
    (tmp_path / "features.json").write_text('{"enabled": false}', encoding="utf-8")
    spec = _spec("current", {"default": "config.json", "features": "features.json"})
    app = _app(tmp_path, routes=(spec,))
    _, registry = _install(app)

    assert isinstance(registry, WatcherRegistry)
    registry.poll_all()
    assert registry.get(_key(spec)).current == {"ok": True}
    assert registry.get(_key(spec, "features")).current == {"enabled": False}
    assert app.ctx == {}
    assert "watchers" not in _resolve_ctx(app)


def test_route_watcher_preserves_custom_context_without_runtime_registry_ctx_injection(
    tmp_path,
) -> None:
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    stale_registry = WatcherRegistry()
    app = _app(tmp_path)
    app.ctx = {"watchers": stale_registry}
    _install(app)

    assert app.ctx["watchers"] is stale_registry
    assert _resolve_ctx(app).watchers is stale_registry


def test_route_watcher_preserves_callable_context_and_exposes_runtime_registry(tmp_path) -> None:
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")

    def original_ctx(**_kwargs):
        return {"cache": "enabled"}

    app = _app(tmp_path)
    app.ctx = original_ctx
    _install(app)

    assert app.ctx is original_ctx
    rendered = _resolve_ctx(app)
    assert rendered.cache == "enabled"
    assert "watchers" not in rendered


@pytest.mark.asyncio
async def test_route_watcher_lifespan_starts_and_stops_registered_handles(tmp_path) -> None:
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    spec = _spec("current", {"default": "config.json"})
    app = _app(tmp_path, routes=(spec,))
    contribution, registry = _install(app)
    handle = registry.get(_key(spec))

    async with contribution.lifespan[0](app):
        assert handle.running is True

    assert handle.running is False


def test_route_watcher_never_calls_an_http_endpoint_on_change(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"count": 1}', encoding="utf-8")

    def current(self):
        raise AssertionError("watchers must not invoke endpoint handlers directly")

    spec = _spec("current", {"default": "config.json"}, current, owner="_TriggeredModel")
    managed_execution = SimpleNamespace(dispatch_callable=MagicMock())
    app = _app(tmp_path, routes=(spec,), managed=managed_execution)
    _, registry = _install(app)

    registry.poll_all()
    managed_execution.dispatch_callable.assert_not_called()

    time.sleep(0.01)
    path.write_text('{"count": 2}', encoding="utf-8")
    registry.poll_all()

    managed_execution.dispatch_callable.assert_not_called()
    assert registry.get(_key(spec)).current == {"count": 2}


def test_route_watcher_dispatches_a_watch_method_through_managed_execution(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"count": 1}', encoding="utf-8")

    def reload(self):
        raise AssertionError("watchers must not invoke private method handlers directly")

    spec = _spec("reload", {"default": "config.json"}, reload, owner="_WatchModel")
    managed_execution = SimpleNamespace(dispatch_callable=MagicMock())
    app = _app(tmp_path, privates=(spec,), managed=managed_execution)
    _, registry = _install(app)

    assert registry.get(_key(spec)) is not None
    registry.poll_all()
    managed_execution.dispatch_callable.assert_not_called()

    time.sleep(0.01)
    path.write_text('{"count": 2}', encoding="utf-8")
    registry.poll_all()

    managed_execution.dispatch_callable.assert_called_once()
    args, kwargs = managed_execution.dispatch_callable.call_args
    dispatched = kwargs.get("call") or (args[0] if args else None)
    assert dispatched is reload
    assert kwargs.get("ctx", {})["watcher_event"].snapshot.current == {"count": 2}


def test_route_watcher_triggered_context_syncs_dynamic_endpoint_watchers(tmp_path) -> None:
    config_path = tmp_path / "config.json"
    keep_path = tmp_path / "keep.json"
    stale_path = tmp_path / "stale.json"
    config_path.write_text('{"count": 1}', encoding="utf-8")
    keep_path.write_text('{"enabled": true}', encoding="utf-8")
    stale_path.write_text('{"stale": true}', encoding="utf-8")
    calls = []
    expected_files = {"keep": "keep.json", "stale": "stale.json"}

    def record_artifact(self, artifact_name: str, source: str):
        calls.append(
            {
                "artifact_name": artifact_name,
                "source": source,
                "event": self.ctx.watcher_event.snapshot.current,
                "namespace": self.ctx.watcher_namespace,
                "key": self.ctx.watcher_key,
                "registry_name": self.ctx.watcher_registry_name,
                "method": self.route_spec.http_method,
            }
        )

    def reload(self):
        self.watchers.sync(
            "runtime.artifacts",
            expected_files,
            call=record_artifact,
            payload=lambda name, path: {"artifact_name": name, "source": str(path)},
        )

    spec = _spec("reload", {"default": "config.json"}, reload, owner="_DynamicContextModel")
    app = _app(tmp_path, privates=(spec,))
    _, registry = _install(app)
    keep_key = watcher_namespace_key(None, "runtime.artifacts", "keep")
    stale_key = watcher_namespace_key(None, "runtime.artifacts", "stale")

    registry.poll_all()
    time.sleep(0.01)
    config_path.write_text('{"count": 2}', encoding="utf-8")
    registry.poll_all()

    assert registry.get(keep_key) is not None
    assert registry.get(stale_key) is not None

    expected_files = {"keep": "keep.json"}
    time.sleep(0.01)
    config_path.write_text('{"count": 3}', encoding="utf-8")
    registry.poll_all()

    assert registry.get(keep_key) is not None
    assert registry.get(stale_key) is None

    time.sleep(0.01)
    keep_path.write_text('{"enabled": false}', encoding="utf-8")
    registry.poll_all()

    assert calls == [
        {
            "artifact_name": "keep",
            "source": "keep.json",
            "event": {"enabled": False},
            "namespace": "runtime.artifacts",
            "key": "keep",
            "registry_name": keep_key,
            "method": "PRIVATE",
        }
    ]


@pytest.mark.asyncio
async def test_dynamic_sync_auto_starts_watchers_when_lifespan_is_active(tmp_path) -> None:
    config_path = tmp_path / "config.json"
    artifact_path = tmp_path / "artifact.json"
    config_path.write_text('{"count": 1}', encoding="utf-8")
    artifact_path.write_text('{"ready": true}', encoding="utf-8")

    def record_artifact(self):
        return None

    def reload(self):
        self.watchers.sync(
            "runtime.artifacts",
            {"artifact": "artifact.json"},
            call=record_artifact,
        )

    spec = _spec("reload", {"default": "config.json"}, reload, owner="_ActiveDynamicModel")
    app = _app(tmp_path, privates=(spec,))
    contribution, registry = _install(app)
    artifact_key = watcher_namespace_key(None, "runtime.artifacts", "artifact")

    async with contribution.lifespan[0](app):
        time.sleep(0.01)
        config_path.write_text('{"count": 2}', encoding="utf-8")
        registry.poll_all()
        await asyncio.sleep(0)
        dynamic = registry.get(artifact_key)
        assert dynamic is not None
        assert dynamic.running is True

    assert registry.get(artifact_key).running is False


@pytest.mark.asyncio
async def test_route_watcher_lifespan_starts_nothing_in_a_cli_worker(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic import workers as workers_module

    monkeypatch.setattr(workers_module, "_worker", None)
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    spec = _spec("current", {"default": "config.json"})
    app = _app(tmp_path, routes=(spec,))
    contribution, registry = _install(app)
    handle = registry.get(_key(spec))

    workers_module._enter_worker(workers_module.WorkerInfo("cli", None, None))
    async with contribution.lifespan[0](app):
        assert registry.active is False
        assert handle.running is False


def _child(tmp_path, application_id: str, file_name: str):
    (tmp_path / file_name).write_text("{}", encoding="utf-8")
    return _spec("current", {"default": file_name}, owner="Feed", application_id=application_id)


def test_equal_class_names_in_two_merged_children_keep_both_watchers(tmp_path) -> None:
    first = _child(tmp_path, "one", "one.json")
    second = _child(tmp_path, "two", "two.json")
    app = _app(tmp_path, routes=(first, second))
    contribution, registry = _install(app)

    async def run() -> None:
        async with contribution.lifespan[0](app):
            assert registry.get(_key(first)).running is True
            assert registry.get(_key(second)).running is True
            assert registry.get(_key(first)) is not registry.get(_key(second))

    asyncio.run(run())


def test_equal_sync_namespaces_in_two_merged_children_do_not_collide(tmp_path) -> None:
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    registry = WatcherRegistry(base_path=tmp_path)
    registry.sync("shared", {"a": "a.json"}, application_id="one")
    registry.sync("shared", {"a": "a.json"}, application_id="two")

    assert registry.get(watcher_namespace_key("one", "shared", "a")) is not None
    assert registry.get(watcher_namespace_key("two", "shared", "a")) is not None

    registry.sync("shared", {}, application_id="one")
    assert registry.get(watcher_namespace_key("one", "shared", "a")) is None
    assert registry.get(watcher_namespace_key("two", "shared", "a")) is not None


def test_merged_child_watch_callback_gets_the_child_context(tmp_path) -> None:
    path = tmp_path / "child.json"
    path.write_text('{"n": 1}', encoding="utf-8")

    def reload(self):
        return None

    spec = _spec("reload", {"default": "child.json"}, reload, owner="Feed", application_id="kid")
    managed = SimpleNamespace(dispatch_callable=MagicMock())
    app = _app(tmp_path, privates=(spec,), managed=managed)
    _, registry = _install(app)

    registry.poll_all()
    time.sleep(0.01)
    path.write_text('{"n": 2}', encoding="utf-8")
    registry.poll_all()

    managed.dispatch_callable.assert_called_once()
    assert managed.dispatch_callable.call_args.kwargs["ctx"]["watcher_owner"] == "Feed"
