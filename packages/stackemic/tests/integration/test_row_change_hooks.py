"""Change hooks get every committed local row change and every applied remote change."""

from __future__ import annotations

import asyncio
import time

from stackemic.core.contracts.changes import RowChange
from stackemic.mesh import LocalNetwork
from stackemic.plugins.caching import Cache
from stackemic.plugins.sdk import ChangeHook
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.changes import ChangeDispatcher

from ._network_helpers import NetNote, NetNoteStack, make_app
from .network_support import (
    build_app,
    fast_network,
    install_certificate,
    new_network_seed,
    seed_peer,
    wait_until,
)


def _recording_hook(sink: list[RowChange], tables=None):
    return ChangeHook(run=sink.append, tables=tables)


def test_the_dispatcher_sees_committed_local_changes_and_nothing_after_a_rollback(
    tmp_path,
) -> None:
    app = make_app(tmp_path, "hooks", network=None, plugins=[Cache(invalidate_on_change=False)])
    initialize_managed_schema_if_needed(app)
    seen: list[RowChange] = []
    other: list[RowChange] = []
    app._change_dispatcher._hooks = (
        _recording_hook(seen),
        _recording_hook(other, tables=("unrelated",)),
    )
    try:
        with app.database_runtime.session_local() as session:
            note = NetNote(title="a")
            session.add(note)
            session.commit()
            row_id = str(note.id)
        assert seen == [RowChange("net_notes", row_id, "insert", "local", None)]
        with app.database_runtime.session_local() as session:
            session.get(NetNote, row_id).title = "b"
            session.commit()
        with app.database_runtime.session_local() as session:
            session.delete(session.get(NetNote, row_id))
            session.commit()
        assert [change.operation for change in seen] == ["insert", "update", "delete"]
        assert {change.row_id for change in seen} == {row_id}
        before = len(seen)
        with app.database_runtime.session_local() as session:
            session.add(NetNote(title="gone"))
            session.flush()
            session.rollback()
        assert len(seen) == before
        assert other == []
    finally:
        app.database_runtime.engine.dispose()


def test_an_app_without_hooks_still_publishes_table_changes(tmp_path) -> None:
    app = make_app(tmp_path, "no-hooks", network=None)
    initialize_managed_schema_if_needed(app)

    async def run() -> list:
        async with app.live.subscribe(["tables.net_notes"]) as subscription:
            await subscription.__anext__()
            with app.database_runtime.session_local() as session:
                session.add(NetNote(title="a"))
                session.commit()
            return [await asyncio.wait_for(subscription.__anext__(), 2)]

    try:
        events = asyncio.run(run())
        assert [(e.topic, e.kind, e.data["operation"]) for e in events] == [
            ("tables.net_notes", "event", "insert")
        ]
    finally:
        app.database_runtime.engine.dispose()


def test_a_failing_hook_does_not_stop_the_other_hooks(tmp_path) -> None:
    app = make_app(
        tmp_path, "hooks-fail", network=None, plugins=[Cache(invalidate_on_change=False)]
    )
    initialize_managed_schema_if_needed(app)
    seen: list[RowChange] = []

    def fail(change: RowChange) -> None:
        raise RuntimeError("boom")

    app._change_dispatcher._hooks = (ChangeHook(run=fail), _recording_hook(seen))
    try:
        with app.database_runtime.session_local() as session:
            session.add(NetNote(title="a"))
            session.commit()
        assert len(seen) == 1
    finally:
        app.database_runtime.engine.dispose()


async def test_the_second_node_records_a_remote_change_after_sync(tmp_path) -> None:
    transport = LocalNetwork()
    seed = new_network_seed()
    scopes = {NetNote: "owner"}
    nodes = []
    for name in ("one", "two"):
        app = build_app(
            tmp_path,
            name,
            fast_network(transport, roles=("runner",), scopes=scopes, sync_interval_seconds=0.05),
            stacks=[NetNoteStack],
        )
        install_certificate(app, seed)
        nodes.append(app)
    first, second = nodes
    seed_peer(first, second)
    seed_peer(second, first)
    remote: list[RowChange] = []
    second._change_dispatcher = ChangeDispatcher((_recording_hook(remote),), second.live)
    started = []
    try:
        for app in nodes:
            await app.network.start()
            started.append(app)
        with first.database_runtime.session_local() as session:
            note = NetNote(title="from one")
            session.add(note)
            session.commit()
            row_id = str(note.id)
        await wait_until(lambda: bool(remote))
        assert RowChange("net_notes", row_id, "insert", "remote", first.network.node_id) in remote
        assert not any(change.origin == "local" for change in remote)
    finally:
        for app in started:
            await app.network.stop()
        for app in nodes:
            app.database_runtime.engine.dispose()


async def test_a_replicated_insert_on_one_node_invalidates_the_tag_on_the_other(tmp_path) -> None:
    from stackemic.plugins.caching import CacheEntry, InMemoryCache

    transport = LocalNetwork()
    seed = new_network_seed()
    nodes = []
    caches = []
    for name in ("one", "two"):
        cache = Cache(backend=InMemoryCache())
        app = build_app(
            tmp_path,
            name,
            fast_network(
                transport, roles=("runner",), scopes={NetNote: "owner"}, sync_interval_seconds=0.05
            ),
            stacks=[NetNoteStack],
            plugins=[cache],
        )
        install_certificate(app, seed)
        nodes.append(app)
        caches.append(cache)
    first, second = nodes
    seed_peer(first, second)
    seed_peer(second, first)
    backend = caches[1].backend
    backend.set("k", CacheEntry(value=1, created_at=time.time(), tags={"net_notes"}))
    started = []
    try:
        for app in nodes:
            await app.network.start()
            started.append(app)
        with first.database_runtime.session_local() as session:
            session.add(NetNote(title="from one"))
            session.commit()
        await wait_until(lambda: backend.get("k") is None)
    finally:
        for app in started:
            await app.network.stop()
        for app in nodes:
            app.database_runtime.engine.dispose()
