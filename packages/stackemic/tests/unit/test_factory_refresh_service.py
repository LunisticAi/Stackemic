# Factory source bindings such as data and entry are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

import asyncio
import pickle
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.sdk import (
    NO_ADAPTER_REFRESH,
    Adapter,
    AdapterBuildResult,
    FactoryRefreshChange,
)
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.factories import FactoryExpansionError
from stackemic.databases import SQLite
from stackemic.runtime import (
    FactoryRefreshFailed,
    FactoryRefreshReceipt,
    FactoryRevision,
    FactoryRevisionMismatch,
    FactoryRevisionSnapshot,
)
from starlette.applications import Starlette

from packages.stackemic.tests.conftest import make_test_documentation_contribution

CATALOG: list[str] = ["alpha"]
AUTOSTARTED: set[str] = set()


class _RecordingAdapter(Adapter):
    name = "recording"
    output_kind = "asgi"

    def __init__(self) -> None:
        self.changes: list[FactoryRefreshChange] = []
        self.fail = False

    def build(self, ctx):
        return AdapterBuildResult(
            target=Starlette(routes=[]),
            documentation=make_test_documentation_contribution(ctx.output_name, ctx.adapter_name),
        )

    def prepare_refresh(self, ctx, change):
        if self.fail:
            raise RuntimeError("adapter refused")
        self.changes.append(change)
        return NO_ADAPTER_REFRESH


class _UnsupportedAdapter(Adapter):
    name = "unsupported"
    output_kind = "asgi"

    def build(self, ctx):
        return AdapterBuildResult(
            target=Starlette(routes=[]),
            documentation=make_test_documentation_contribution(ctx.output_name, ctx.adapter_name),
        )


class Catalog(Factory, refreshable=True):
    def load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name=name.capitalize(), slug=name) for name in CATALOG],
            starts=[SimpleNamespace(name=name.capitalize(), slug=name) for name in AUTOSTARTED],
        )

    for entry in data.entries:

        class Item(Stack(BaseModel)):
            __name__ = f"{entry.name}Item"

            @GET(f"items/{entry.slug}")
            def read(self) -> str:
                return entry.slug

    for start in data.starts:

        class AutostartedItem(Stack(BaseModel)):
            __name__ = f"{start.name}Autostarted"

            @GET(f"autostarted/{start.slug}", autostart="jobs")
            def read(self) -> str:
                return start.slug


@pytest.fixture(autouse=True)
def _reset_catalog():
    CATALOG[:] = ["alpha"]
    AUTOSTARTED.clear()
    yield
    CATALOG[:] = ["alpha"]
    AUTOSTARTED.clear()


def _app(adapter: Adapter | None = None, **kwargs) -> Stackemic:
    return Stackemic(
        "refresh-service",
        factories=[Catalog],
        adapters=[adapter or _RecordingAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        **kwargs,
    )


def _entries(app: Stackemic) -> set[str]:
    return {route.path.rsplit("/", 1)[-1] for route in app.config.routes}


def test_unchanged_catalog_is_a_no_op() -> None:
    app = _app()
    config = app.config

    receipt = asyncio.run(app.factories.refresh(Catalog))

    assert isinstance(receipt, FactoryRefreshReceipt)
    assert receipt.changed is False
    assert receipt.revision == 1
    assert app.config is config
    assert app.factories.revision(Catalog) == FactoryRevision(
        receipt.factory, 1, receipt.fingerprint
    )


def test_changed_catalog_commits_a_new_revision() -> None:
    adapter = _RecordingAdapter()
    app = _app(adapter)
    before = app.config.hash
    CATALOG.append("beta")

    receipt = asyncio.run(app.factories.refresh(Catalog))

    assert receipt.changed is True
    assert receipt.revision == 2
    assert len(receipt.added) == 1 and receipt.removed == () and receipt.updated == ()
    assert any(route.id == receipt.added[0] for route in app.config.routes)
    assert _entries(app) == {"alpha", "beta"}
    assert app.config.hash != before
    assert app._executor.config is app.config
    assert app.adapter_contexts["recording"].config is app.config
    assert app.outputs["recording"].context is app.adapter_contexts["recording"]
    assert [change.added for change in adapter.changes] == [receipt.added]
    assert app.factories.revisions() == {receipt.factory: receipt.fingerprint}
    routes = {factory.key: factory.route_ids for factory in app.factories.routes()}
    assert routes[receipt.factory] >= set(receipt.added)
    assert app.factories.owns_route(receipt.added[0]) == receipt.factory


def test_removed_entry_is_reported_and_dropped() -> None:
    CATALOG[:] = ["alpha", "beta"]
    app = _app()
    CATALOG[:] = ["alpha"]

    receipt = asyncio.run(app.factories.refresh(Catalog))

    assert receipt.changed is True
    assert receipt.added == ()
    assert len(receipt.removed) == 1
    assert _entries(app) == {"alpha"}
    assert app.factories.owns_route(receipt.removed[0]) is None


def test_failed_load_keeps_the_previous_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app()
    config = app.config
    fingerprint = app.factories.revision(Catalog).fingerprint

    def broken_load(self):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(Catalog, "load", broken_load)

    with pytest.raises(FactoryRefreshFailed) as raised:
        asyncio.run(app.factories.refresh(Catalog))

    assert raised.value.code == "factory_refresh_failed"
    assert raised.value.previous_revision == 1
    assert raised.value.previous_fingerprint == fingerprint
    assert raised.value.reason == "RuntimeError: catalog unavailable"
    assert raised.value.to_payload()["factory"] == raised.value.factory
    assert app.config is config
    assert app.factories.revision(Catalog).revision == 1


def test_failed_adapter_prepare_keeps_the_previous_revision() -> None:
    adapter = _RecordingAdapter()
    app = _app(adapter)
    config = app.config
    CATALOG.append("beta")
    adapter.fail = True

    with pytest.raises(FactoryRefreshFailed) as raised:
        asyncio.run(app.factories.refresh(Catalog))

    assert "RuntimeError: adapter refused" in raised.value.reason
    assert app.config is config
    assert _entries(app) == {"alpha"}
    assert app.factories.revision(Catalog).revision == 1


def test_route_rule_violation_at_refresh_is_wrapped() -> None:
    app = _app()
    CATALOG.append("beta")
    AUTOSTARTED.add("beta")

    with pytest.raises(FactoryRefreshFailed) as raised:
        asyncio.run(app.factories.refresh(Catalog))

    assert "declares autostart services; a refreshable Factory serves endpoints only." in (
        raised.value.reason
    )
    assert _entries(app) == {"alpha"}


def test_route_rule_violation_at_boot_is_rejected() -> None:
    CATALOG[:] = ["alpha"]
    AUTOSTARTED.add("alpha")

    with pytest.raises(FactoryExpansionError, match="declares autostart services"):
        _app()


def test_unknown_factory_is_rejected() -> None:
    app = _app()

    class Other(Factory, refreshable=True):
        pass

    with pytest.raises(ValueError) as raised:
        asyncio.run(app.factories.refresh(Other))

    assert str(raised.value) == (
        "'test_unknown_factory_is_rejected.<locals>.Other' is not a refreshable Factory "
        "of application 'refresh-service'."
    )


def test_adapter_without_prepare_refresh_fails_at_boot() -> None:
    with pytest.raises(TypeError) as raised:
        _app(_UnsupportedAdapter())

    assert str(raised.value) == (
        "Adapter output 'unsupported' (unsupported) does not implement prepare_refresh; "
        "refreshable Factories require every adapter to support Factory refresh."
    )


def test_refreshable_child_application_is_rejected() -> None:
    child = _app()

    with pytest.raises(ValueError) as raised:
        Stackemic(
            "host",
            stacks=[Stack(BaseModel)],
            adapters=[_RecordingAdapter()],
            apps=[child],
            apps_modes={"refresh-service": "merge"},
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

    assert str(raised.value) == (
        "Application 'refresh-service' declares refreshable Factories "
        "and cannot be composed into another application."
    )


def test_synchronize_follows_a_runtime_that_refreshed() -> None:
    runtime = _app()
    worker = _app()
    CATALOG.append("beta")
    asyncio.run(runtime.factories.refresh(Catalog))
    assert worker.factories.revisions() != runtime.factories.revisions()

    worker.factories.synchronize(runtime.factories.snapshots())

    assert worker.factories.revisions() == runtime.factories.revisions()
    assert _entries(worker) == {"alpha", "beta"}


def test_synchronize_follows_a_runtime_that_is_behind_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _app()
    CATALOG.append("beta")
    worker = _app()
    assert _entries(worker) == {"alpha", "beta"}

    def forbidden_load(self):
        raise AssertionError("synchronize must not call load()")

    monkeypatch.setattr(Catalog, "load", forbidden_load)

    worker.factories.synchronize(runtime.factories.snapshots())

    assert worker.factories.revisions() == runtime.factories.revisions()
    assert _entries(worker) == {"alpha"}


def test_synchronize_without_revision_data_reports_a_mismatch() -> None:
    runtime = _app()
    worker = _app()
    CATALOG.append("beta")
    asyncio.run(runtime.factories.refresh(Catalog))
    key, snapshot = next(iter(runtime.factories.snapshots().items()))

    with pytest.raises(FactoryRevisionMismatch) as raised:
        worker.factories.synchronize({key: replace(snapshot, data=None)})

    assert raised.value.code == "factory_revision_mismatch"
    assert raised.value.factory == key
    assert str(raised.value) == (
        f"Factory '{key}' cannot follow the running application's revision: "
        "the request carried no revision data for a worker that needs it."
    )


def test_synchronize_with_different_factories_reports_a_mismatch() -> None:
    runtime = _app()
    worker = _app()
    snapshots = {
        **runtime.factories.snapshots(),
        "extra.Factory": FactoryRevisionSnapshot("x", b""),
    }

    with pytest.raises(FactoryRevisionMismatch) as raised:
        worker.factories.synchronize(snapshots)

    assert raised.value.factory == "extra.Factory"
    assert str(raised.value).endswith(
        "the worker and the running application declare different refreshable Factories; "
        "restart the application runtime."
    )


def test_unreproducible_revision_data_reports_a_mismatch() -> None:
    runtime = _app()
    worker = _app()
    CATALOG.append("beta")
    asyncio.run(runtime.factories.refresh(Catalog))
    key, snapshot = next(iter(runtime.factories.snapshots().items()))
    before = worker.factories.revisions()

    with pytest.raises(FactoryRevisionMismatch) as raised:
        worker.factories.synchronize({key: replace(snapshot, fingerprint="0" * 64)})

    assert f"not {'0' * 64}; the generated surfaces depend on state outside load()." in str(
        raised.value
    )
    assert worker.factories.revisions() == before
    assert _entries(worker) == {"alpha"}


def test_unpicklable_load_data_fails_at_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    def unpicklable_load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name="Alpha", slug="alpha")],
            starts=[],
            lock=threading.Lock(),
        )

    monkeypatch.setattr(Catalog, "load", unpicklable_load)

    with pytest.raises(FactoryExpansionError) as raised:
        _app()

    assert str(raised.value).startswith(
        f"Refreshable Factory '{Catalog.__module__}.{Catalog.__qualname__}' load() returned "
        "data that cannot be pickled ("
    )
    assert str(raised.value).endswith(
        "); CLI worker processes receive each revision's data from the running application."
    )


def test_unpicklable_load_data_fails_the_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app()
    config = app.config

    def unpicklable_load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name="Beta", slug="beta")], starts=[], lock=threading.Lock()
        )

    monkeypatch.setattr(Catalog, "load", unpicklable_load)

    with pytest.raises(FactoryRefreshFailed) as raised:
        asyncio.run(app.factories.refresh(Catalog))

    assert "cannot be pickled" in raised.value.reason
    assert app.config is config
    assert app.factories.revision(Catalog).revision == 1


def test_snapshots_carry_the_committed_revision_data() -> None:
    app = _app()
    CATALOG.append("beta")
    asyncio.run(app.factories.refresh(Catalog))
    key = app.factories.revision(Catalog).factory

    snapshot = app.factories.snapshots()[key]

    assert snapshot.fingerprint == app.factories.revision(Catalog).fingerprint
    assert snapshot.data is not None
    assert [entry.slug for entry in pickle.loads(snapshot.data).entries] == ["alpha", "beta"]


def test_endpoint_context_exposes_factories() -> None:
    app = _app()
    spec = RouteSpec(id="x", owner="X", path="/x", http_method="GET", method_name="x")

    context = EndpointContext(app=app, request=None, route_spec=spec)

    assert context.factories is app.factories


def test_endpoint_context_without_an_application_has_no_factories() -> None:
    spec = RouteSpec(id="x", owner="X", path="/x", http_method="GET", method_name="x")

    with pytest.raises(RuntimeError, match="No Factory refresh service available"):
        EndpointContext(app=None, request=None, route_spec=spec).factories
