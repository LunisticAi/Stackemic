from types import SimpleNamespace

import pytest
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.context.values import Ctx
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.models.watch_targets import watcher_registry_key
from stackemic.runtime.serve.live.watchers import WatcherRegistry


def _route_spec(**kwargs) -> RouteSpec:
    return RouteSpec(
        id="Settings:GET:/settings",
        owner="Settings",
        path="/settings",
        http_method="GET",
        method_name="current",
        type_info=TypeInfo(),
        options=RouteOptions(),
        watchers=kwargs.get("watchers"),
    )


def _context(route_spec: RouteSpec, registry: WatcherRegistry | None = None) -> EndpointContext:
    app = SimpleNamespace(_watcher_registry=registry) if registry is not None else SimpleNamespace()
    return EndpointContext(app=app, request=None, route_spec=route_spec)


def test_endpoint_context_exposes_default_watcher_handle(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"feature": true}', encoding="utf-8")
    registry = WatcherRegistry()
    handle = registry.register(
        watcher_registry_key(None, "Settings", "current", "default"),
        path,
    )
    handle.refresh()

    context = _context(_route_spec(watchers={"default": str(path)}), registry)

    assert context.watcher.current == {"feature": True}
    assert context.watcher.version == 1


def test_endpoint_context_exposes_named_watcher_handles(tmp_path) -> None:
    features = tmp_path / "features.json"
    pricing = tmp_path / "pricing.json"
    features.write_text('{"enabled": true}', encoding="utf-8")
    pricing.write_text('{"plan": "pro"}', encoding="utf-8")
    registry = WatcherRegistry()
    registry.register(
        watcher_registry_key(None, "Settings", "current", "features"), features
    ).refresh()
    registry.register(
        watcher_registry_key(None, "Settings", "current", "pricing"), pricing
    ).refresh()

    context = _context(
        _route_spec(watchers={"features": str(features), "pricing": str(pricing)}),
        registry,
    )

    assert context.watchers.features.current == {"enabled": True}
    assert context.watchers.pricing.current == {"plan": "pro"}


def test_endpoint_context_watcher_reads_memory_not_disk(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"version": 1}', encoding="utf-8")
    registry = WatcherRegistry()
    handle = registry.register(watcher_registry_key(None, "Settings", "current", "default"), path)
    handle.refresh()
    context = _context(_route_spec(watchers={"default": str(path)}), registry)

    path.write_text('{"version": 2}', encoding="utf-8")

    assert context.watcher.current == {"version": 1}
    registry.poll_all()
    assert context.watcher.current == {"version": 2}


def test_endpoint_context_without_watcher_metadata_raises_attribute_error() -> None:
    context = _context(_route_spec())

    with pytest.raises(AttributeError):
        _ = context.watcher
    with pytest.raises(AttributeError):
        _ = context.watchers


def test_endpoint_context_exposes_managed_dynamic_watcher_sync(tmp_path) -> None:
    path = tmp_path / "dynamic.json"
    path.write_text('{"enabled": true}', encoding="utf-8")
    registry = WatcherRegistry(base_path=tmp_path)
    app = SimpleNamespace(
        _watcher_registry=registry,
        _watcher_bind_callback=lambda **_kwargs: None,
    )
    context = EndpointContext(
        app=app,
        request=None,
        route_spec=_route_spec(),
        _ctx=Ctx(),
    )

    handle = context.watchers.sync(
        "runtime.dynamic",
        {"default": "dynamic.json"},
        call=lambda self: None,
    )["default"]
    assert handle.path == path

    snapshot = registry.refresh("root/runtime.dynamic:default")
    assert snapshot.current == {"enabled": True}
    assert "watchers" not in context.ctx


def test_sync_replaces_a_current_tenant_folder_with_the_scope_tenant(tmp_path) -> None:
    from stackemic.core.identity.tenancy import tenant_scope
    from stackemic.core.models.watch_targets import Folder

    seen: dict[str, object] = {}

    class _Registry:
        def sync(self, namespace, targets, **kwargs):
            seen["targets"] = dict(targets)
            return {}

        def report_overlaps(self, *, boot):
            seen["boot"] = boot

    app = SimpleNamespace(_watcher_registry=_Registry(), _watcher_bind_callback=lambda **_: None)
    context = EndpointContext(app=app, request=None, route_spec=_route_spec(), _ctx=Ctx())
    with tenant_scope("t1"):
        context.watchers.sync("ns", {"a": Folder("p"), "b": Folder("q", tenant=None)}, call=print)

    assert seen["targets"]["a"].tenant == "t1"
    assert seen["targets"]["b"].tenant is None
    assert seen["boot"] is False
