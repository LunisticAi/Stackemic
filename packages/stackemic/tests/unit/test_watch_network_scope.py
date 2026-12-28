from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from stackemic.core.models.watch_targets import Folder
from stackemic.mesh.lease_errors import LeaseLost
from stackemic.runtime.boot.config.defaults import RouteWatcher
from stackemic.runtime.serve.live.scanning import ScannerPool
from stackemic.runtime.serve.live.watch_lease import (
    WatchLease,
    require_network_scope,
    watch_lease_name,
)

LEASE_NAME = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")


class _Authority:
    """One lease authority that two applications share."""

    def __init__(self) -> None:
        self.holders: dict[str, str] = {}


class _Leases:
    def __init__(self, authority: _Authority, node: str) -> None:
        self._authority = authority
        self._node = node

    def _scope(self, network):
        return "network"

    async def acquire(self, name, *, network=None, **_kwargs):
        holder = self._authority.holders.setdefault(name, self._node)
        if holder != self._node:
            return None
        return SimpleNamespace(name=name, node=self._node, valid=lambda: True)

    async def renew(self, lease):
        if self._authority.holders.get(lease.name) != self._node:
            raise LeaseLost("lost")
        return lease

    async def release(self, lease):
        if self._authority.holders.get(lease.name) == self._node:
            del self._authority.holders[lease.name]


def _node(tmp_path, authority: _Authority, node: str, spec):
    managed = SimpleNamespace(
        dispatch_callable=MagicMock(),
        _portal_call=lambda func, *args, **kwargs: asyncio.run(func(*args, **kwargs)),
        private_registry=SimpleNamespace(all=lambda: (spec,)),
    )
    app = SimpleNamespace(
        project_root=tmp_path,
        ctx={},
        session_factory=None,
        config=SimpleNamespace(iter_routes=lambda: iter(())),
        files=SimpleNamespace(
            watch_root=lambda location, path, tenant: (
                tmp_path,
                tuple(path.split("/")) if path else (),
            )
        ),
        leases=_Leases(authority, node),
        _managed_execution=managed,
    )
    contribution = RouteWatcher().build(None)  # type: ignore[arg-type]
    contribution.runtime_initializers[0](app, SimpleNamespace())
    registry = app._watcher_registry
    registry._pool = ScannerPool()
    return app, registry, managed


def _spec(**folder_kwargs):
    folder = Folder(
        "w", poll_interval=0.03, settle_seconds=0.05, max_settle_seconds=1.0, **folder_kwargs
    )
    return SimpleNamespace(
        owner="M",
        owner_model_id="global:t.M",
        method_name="m",
        handler=lambda self: None,
        watchers={"default": folder},
        application_id=None,
    )


def _wait(predicate, timeout=4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_lease_names_fit_the_lease_rules() -> None:
    assert LEASE_NAME.fullmatch(watch_lease_name("root/global:t.M.m:default"))


def test_exactly_one_node_delivers_and_the_other_takes_over_after_a_stop(tmp_path) -> None:
    (tmp_path / "w").mkdir()
    authority = _Authority()
    spec = _spec(scope="network")
    first_app, first, first_managed = _node(tmp_path, authority, "a", spec)
    second_app, second, second_managed = _node(tmp_path, authority, "b", spec)
    first.start_all()
    time.sleep(0.2)
    second.start_all()
    time.sleep(0.3)
    try:
        (tmp_path / "w" / "one.json").write_text("1")
        assert _wait(
            lambda: (
                first_managed.dispatch_callable.call_count
                + second_managed.dispatch_callable.call_count
                >= 1
            )
        )
        time.sleep(0.3)
        counts = sorted(
            [
                first_managed.dispatch_callable.call_count,
                second_managed.dispatch_callable.call_count,
            ]
        )
        assert counts == [0, 1]
        holder, other, other_managed = (
            (first, second, second_managed)
            if first_managed.dispatch_callable.call_count == 1
            else (second, first, first_managed)
        )

        holder.stop_all()
        # The other node can take the free lease before this line runs.
        assert ("a" if holder is first else "b") not in authority.holders.values()
        (tmp_path / "w" / "two.json").write_text("2")
        assert _wait(lambda: other_managed.dispatch_callable.call_count == 1)
    finally:
        first.stop_all()
        second.stop_all()


def test_a_node_without_the_lease_keeps_its_changes_pending_for_a_takeover(tmp_path) -> None:
    (tmp_path / "w").mkdir()
    authority = _Authority()
    spec = _spec(scope="network")
    first_app, first, first_managed = _node(tmp_path, authority, "a", spec)
    second_app, second, second_managed = _node(tmp_path, authority, "b", spec)
    first.start_all()
    time.sleep(0.2)
    second.start_all()
    time.sleep(0.3)
    try:
        (tmp_path / "w" / "one.json").write_text("1")
        assert _wait(
            lambda: (
                first_managed.dispatch_callable.call_count
                + second_managed.dispatch_callable.call_count
                == 1
            )
        )
        time.sleep(0.3)
        holder, other, other_managed = (
            (first, second, second_managed)
            if first_managed.dispatch_callable.call_count == 1
            else (second, first, first_managed)
        )
        assert other_managed.dispatch_callable.call_count == 0
        (waiting,) = set(other.handles.values())
        assert waiting.last_error is None
        assert waiting.delivery.failures == 0
        assert waiting.delivery.pending_changes == 1

        holder.stop_all()
        (tmp_path / "w" / "two.json").write_text("2")

        def delivered() -> list[str]:
            return [
                change.path
                for call in other_managed.dispatch_callable.call_args_list
                for change in call.kwargs["ctx"]["watcher_event"].changes
            ]

        # The takeover can start before the second file is there: then it comes in a second event.
        assert _wait(lambda: len(delivered()) >= 2)
        assert delivered() == ["one.json", "two.json"]
    finally:
        first.stop_all()
        second.stop_all()


def test_a_local_scope_folder_ignores_leases(tmp_path) -> None:
    (tmp_path / "w").mkdir()
    authority = _Authority()
    spec = _spec()
    app, registry, managed = _node(tmp_path, authority, "a", spec)
    registry.start_all()
    time.sleep(0.2)
    try:
        (tmp_path / "w" / "one.json").write_text("1")
        assert _wait(lambda: managed.dispatch_callable.call_count == 1)
        assert authority.holders == {}
    finally:
        registry.stop_all()


def test_network_scope_without_a_network_is_refused(tmp_path) -> None:
    class _NoNetwork:
        def _scope(self, network):
            raise RuntimeError("Network leases need network=Network(...) on Stackemic.")

    with pytest.raises(ValueError, match="needs network=Network"):
        require_network_scope(SimpleNamespace(leases=_NoNetwork()))
    with pytest.raises(ValueError, match="needs network=Network"):
        require_network_scope(SimpleNamespace(leases=None))


def test_a_lost_lease_is_dropped_and_taken_again(tmp_path) -> None:
    authority = _Authority()
    app = SimpleNamespace(
        leases=_Leases(authority, "a"),
        _managed_execution=SimpleNamespace(
            _portal_call=lambda func, *args, **kwargs: asyncio.run(func(*args, **kwargs))
        ),
    )
    gate = WatchLease(app, "id")
    assert gate.holds() is True
    authority.holders[gate.name] = "b"
    assert gate.holds() is False
    del authority.holders[gate.name]
    assert gate.holds() is True
