from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from contextlib import nullcontext

import pytest
from sqlalchemy import func, select, text, update

pytest.importorskip("cryptography")

from stackemic.core.identity.tenancy import tenant_scope
from stackemic.core.session.proxy import Session
from stackemic.mesh import (
    BlobNotFoundError,
    BlobRef,
    BlobTooLargeError,
    NetworkConfigError,
    NetworkTransactionError,
)
from stackemic.mesh.schema import BLOB_HOLDERS_TABLE, BLOBS_TABLE, CHANGES_TABLE
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network.blobs import BlobStore
from stackemic.runtime.network.replication.capture import applying

from ._network_helpers import (
    NetNote,
    make_app,
    make_network,
    new_network_seed,
    provision,
    start_node,
    stop_node,
)

pytestmark = pytest.mark.integration

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX modes")


def ref_of(data: bytes) -> BlobRef:
    return BlobRef(hashlib.sha256(data).hexdigest(), len(data))


@pytest.fixture
def store(tmp_path):
    app = make_app(tmp_path, "store", network=make_network())
    initialize_managed_schema_if_needed(app)
    try:
        yield BlobStore(app.network, tmp_path / "blobs", max_blob_bytes=1_000_000)
    finally:
        app.database_runtime.engine.dispose()


@pytest.fixture
def opened(store):
    store.open()
    return store


def put(store: BlobStore, data: bytes, tenant: str | None = None) -> BlobRef:
    temp, ref, pieces = store.write_temp(data)
    store.install(temp, ref, pieces)
    store.record(ref, tenant)
    return ref


def test_file_methods_need_an_open_store(store, tmp_path):
    ref = ref_of(b"abc")
    with pytest.raises(RuntimeError):
        store.write_temp(b"abc")
    with pytest.raises(RuntimeError):
        store.install(tmp_path / "x", ref, b"")
    with pytest.raises(RuntimeError):
        store.open_partial(ref)
    assert store.object_path(ref.sha256).parent.name == ref.sha256[:2]
    assert store.partial_path(ref.sha256).name == ref.sha256
    assert store.has_object(ref.sha256) is False


@posix_only
def test_open_creates_private_directories_and_cleans_up(store):
    store.root.mkdir(mode=0o700)
    (store.root / "tmp").mkdir(mode=0o700)
    (store.root / "partial").mkdir(mode=0o700)
    leftover = store.root / "tmp" / "half"
    leftover.write_bytes(b"x")
    old = store.root / "partial" / ("a" * 64)
    fresh = store.root / "partial" / ("b" * 64)
    old.write_bytes(b"x")
    fresh.write_bytes(b"x")
    stale = time.time() - 8 * 24 * 3600
    os.utime(old, (stale, stale))
    recent = time.time() - 24 * 3600
    os.utime(fresh, (recent, recent))
    store.open()
    for name in ("", "objects", "partial", "tmp"):
        assert stat.S_IMODE((store.root / name).stat().st_mode) == 0o700
    assert not leftover.exists()
    assert not old.exists()
    assert fresh.exists()
    store.open()


@posix_only
def test_open_refuses_a_shared_root(store):
    store.root.mkdir()
    os.chmod(store.root, 0o770)
    with pytest.raises(NetworkConfigError):
        store.open()


def test_write_temp_hashes_bytes_and_files(opened, tmp_path):
    temp, ref, _ = opened.write_temp(b"abc")
    assert ref == ref_of(b"abc")
    assert temp.read_bytes() == b"abc"
    source = tmp_path / "file.bin"
    source.write_bytes(b"x" * 2_500)
    _, from_path, _ = opened.write_temp(source)
    assert from_path == ref_of(b"x" * 2_500)
    _, from_view, _ = opened.write_temp(memoryview(b"abc"))
    assert from_view == ref


def test_write_temp_refuses_text_and_oversized_sources(opened, tmp_path):
    with pytest.raises(TypeError):
        opened.write_temp("text")
    before = set((opened.root / "tmp").iterdir())
    with pytest.raises(BlobTooLargeError):
        opened.write_temp(b"x" * 1_000_001)
    source = tmp_path / "big.bin"
    source.write_bytes(b"x" * 1_000_001)
    with pytest.raises(BlobTooLargeError):
        opened.write_temp(source)
    assert set((opened.root / "tmp").iterdir()) == before


@posix_only
def test_install_places_a_read_only_object_once(opened):
    first, ref, pieces = opened.write_temp(b"abc")
    path = opened.install(first, ref, pieces)
    assert path == opened.object_path(ref.sha256)
    assert path.read_bytes() == b"abc"
    assert stat.S_IMODE(path.stat().st_mode) == 0o400
    second, again, again_pieces = opened.write_temp(b"abc")
    assert opened.install(second, again, again_pieces) == path
    assert not second.exists()
    assert len(list((opened.root / "objects").rglob(ref.sha256))) == 1


@posix_only
def test_remove_object_removes_a_read_only_object(opened, monkeypatch):
    temp, ref, pieces = opened.write_temp(b"abc")
    path = opened.install(temp, ref, pieces)
    real_unlink = type(path).unlink

    def windows_like_unlink(self, *args, **kwargs):
        if stat.S_IMODE(self.stat().st_mode) & stat.S_IWUSR == 0:
            raise PermissionError("read-only file")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(path), "unlink", windows_like_unlink)
    opened.remove_object(ref.sha256)
    assert not path.exists()
    opened.remove_object(ref.sha256)
    opened.remove_object(ref_of(b"unknown").sha256)


def test_record_is_idempotent_per_tenant(opened):
    ref = ref_of(b"abc")
    opened.record(ref, None)
    opened.record(ref, None)
    opened.record(ref, "t1")
    with opened._runtime.session() as db:
        rows = db.execute(text("SELECT tenant FROM _stackemic_blobs ORDER BY tenant")).all()
    assert [row[0] for row in rows] == ["", "t1"]


def holder_rows(store: BlobStore) -> list[tuple[str, str | None]]:
    with store._runtime.session() as db:
        return [
            (row.sha256, row.tenant)
            for row in db.execute(select(BLOB_HOLDERS_TABLE).order_by(BLOB_HOLDERS_TABLE.c.tenant))
        ]


def holder_changes(store: BlobStore) -> list[tuple[str, str | None]]:
    with store._runtime.session() as db:
        return [
            (row.op, row.tenant)
            for row in db.execute(
                select(CHANGES_TABLE)
                .where(CHANGES_TABLE.c.table_name == BLOB_HOLDERS_TABLE.name)
                .order_by(CHANGES_TABLE.c.log_position)
            )
        ]


def test_a_new_record_writes_one_holder_row_and_a_repeat_writes_none(opened):
    ref = ref_of(b"abc")
    opened.record(ref, "t1")
    opened.record(ref, "t1")
    assert holder_rows(opened) == [(ref.sha256, "t1")]
    assert holder_changes(opened) == [("insert", "t1")]
    opened.record(ref, None)
    assert holder_rows(opened) == [(ref.sha256, None), (ref.sha256, "t1")]
    assert holder_changes(opened) == [("insert", "t1"), ("insert", None)]


def test_forget_deletes_the_holder_rows_of_the_deleted_records(opened):
    ref = put(opened, b"abc", "t1")
    opened.record(ref, "t2")
    opened.forget(ref.sha256, "t1")
    assert holder_rows(opened) == [(ref.sha256, "t2")]
    opened.forget(ref.sha256, "t1")
    assert holder_rows(opened) == [(ref.sha256, "t2")]
    opened.forget(ref.sha256, None)
    assert holder_rows(opened) == []
    assert holder_changes(opened)[-2:] == [("delete", "t1"), ("delete", "t2")]


def test_visible_follows_the_local_rule(opened):
    ref = put(opened, b"abc", "t1")
    assert opened.visible(ref.sha256, None) == 3
    assert opened.visible(ref.sha256, "t1") == 3
    assert opened.visible(ref.sha256, "t2") is None
    shared = put(opened, b"shared")
    assert opened.visible(shared.sha256, "t2") == 6
    opened.remove_object(shared.sha256)
    assert opened.visible(shared.sha256, None) is None


def test_grant_follows_the_remote_rule(opened):
    tenant_only = put(opened, b"abc", "t1")
    assert opened.grant(tenant_only.sha256, None) is None
    assert opened.grant(tenant_only.sha256, "t2") is None
    assert opened.grant(tenant_only.sha256, "t1") == (3, "t1")
    opened.record(tenant_only, None)
    assert opened.grant(tenant_only.sha256, "t1") == (3, None)
    assert opened.grant(tenant_only.sha256, None) == (3, None)


def test_forget_removes_records_by_scope(opened):
    ref = put(opened, b"abc", "t1")
    opened.record(ref, "t2")
    assert opened.forget(ref.sha256, "t1") == (True, True)
    assert opened.forget(ref.sha256, "t1") == (False, True)
    assert opened.forget(ref.sha256, None) == (True, False)


def test_a_partial_file_is_filled_by_offset(opened):
    data = b"0123456789"
    ref = ref_of(data)
    opened.open_partial(ref)
    assert opened.partial_matches(ref) is False
    opened.write_piece(ref.sha256, 4, data[4:])
    assert opened.partial_matches(ref) is False
    opened.write_piece(ref.sha256, 0, data[:4])
    assert opened.partial_matches(ref) is True
    opened.remove_partial(ref.sha256)
    assert opened.partial_matches(ref) is False


def test_partial_matches_rejects_a_flipped_byte(opened):
    data = b"0123456789"
    ref = ref_of(data)
    opened.open_partial(ref)
    opened.write_piece(ref.sha256, 0, b"x" + data[1:])
    assert opened.partial_matches(ref) is False


def test_open_partial_cuts_a_longer_partial_file(opened):
    ref = ref_of(b"abc")
    opened.open_partial(ref)
    opened.write_piece(ref.sha256, 0, b"abcdef")
    opened.open_partial(ref)
    assert opened.partial_path(ref.sha256).read_bytes() == b"abc"


MIB = 1_048_576


def piece_digests(data: bytes) -> bytes:
    return b"".join(
        hashlib.sha256(data[start : start + MIB]).digest() for start in range(0, len(data), MIB)
    )


def test_put_stores_the_piece_list_of_the_blob(opened):
    data = os.urandom(3 * MIB + 5)
    opened._max_blob_bytes = 10 * MIB
    ref = put(opened, data)
    pieces = opened.piece_list(ref)
    assert len(pieces) == 4 * 32
    assert pieces == piece_digests(data)
    assert opened.pieces_path(ref.sha256).read_bytes() == pieces


def test_piece_list_rebuilds_a_deleted_list(opened):
    data = os.urandom(2 * MIB + 1)
    opened._max_blob_bytes = 10 * MIB
    ref = put(opened, data)
    expected = opened.piece_list(ref)
    path = opened.pieces_path(ref.sha256)
    os.chmod(path, 0o600)
    path.unlink()
    assert opened.piece_list(ref) == expected
    assert path.read_bytes() == expected
    os.chmod(path, 0o600)
    path.write_bytes(b"short")
    assert opened.piece_list(ref) == expected


def test_piece_list_of_a_missing_object_raises_blob_not_found(opened):
    ref = put(opened, b"abc")
    opened.remove_object(ref.sha256)
    with pytest.raises(BlobNotFoundError):
        opened.piece_list(ref)
    assert not opened.pieces_path(ref.sha256).exists()


def test_remove_object_removes_the_piece_list(opened):
    ref = put(opened, b"abc")
    assert opened.pieces_path(ref.sha256).exists()
    opened.remove_object(ref.sha256)
    assert not opened.pieces_path(ref.sha256).exists()
    assert not opened.object_path(ref.sha256).exists()


def test_verified_pieces_marks_the_pieces_that_a_partial_file_holds(opened):
    data = os.urandom(2 * MIB + 7)
    opened._max_blob_bytes = 10 * MIB
    ref = ref_of(data)
    pieces = piece_digests(data)
    opened.open_partial(ref)
    opened.write_piece(ref.sha256, MIB, data[MIB : 2 * MIB])
    opened.write_piece(ref.sha256, 0, data[:MIB])
    assert opened.verified_pieces(ref, pieces) == {0, 1}
    opened.write_piece(ref.sha256, MIB + 3, bytes([data[MIB + 3] ^ 1]))
    assert opened.verified_pieces(ref, pieces) == {0}
    opened.write_piece(ref.sha256, 2 * MIB, data[2 * MIB :])
    assert opened.verified_pieces(ref, pieces) == {0, 2}


def test_a_path_source_that_changes_during_put_is_refused(opened, tmp_path, monkeypatch):
    source = tmp_path / "grows.bin"
    source.write_bytes(b"x" * 2_500)
    real_stat = os.stat

    def smaller(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(source):
            return type("Stat", (), {"st_size": 10})()
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", smaller)
    with pytest.raises(ValueError, match="changed during the put"):
        opened.write_temp(source)
    monkeypatch.undo()
    assert not list((opened.root / "tmp").iterdir())


def test_read_range(opened):
    ref = put(opened, b"0123456789")
    assert opened.read_range(ref.sha256, 2, 5) == b"23456"
    assert opened.read_range(ref.sha256, 10, 0) == b""
    with pytest.raises(BlobNotFoundError):
        opened.read_range(ref.sha256, 8, 5)
    opened.remove_object(ref.sha256)
    with pytest.raises(BlobNotFoundError):
        opened.read_range(ref.sha256, 0, 1)


@pytest.fixture
async def node(tmp_path):
    app = make_app(tmp_path, "api", network=make_network())
    provision(app, new_network_seed())
    await start_node(app)
    try:
        yield app.network.api.blobs
    finally:
        await stop_node(app)


async def test_put_accepts_bytes_and_paths(node, tmp_path):
    ref = await node.put(b"hello")
    assert ref == ref_of(b"hello")
    assert node.has(ref.sha256)
    assert node.path(ref.sha256).read_bytes() == b"hello"
    source = tmp_path / "source.bin"
    source.write_bytes(b"from a path")
    assert await node.put(source) == ref_of(b"from a path")
    with pytest.raises(TypeError):
        await node.put("hello")


async def test_blobs_follow_the_tenant_scope(node):
    with tenant_scope("t2"):
        private = await node.put(b"private")
    shared = await node.put(b"shared")
    with tenant_scope("t1"):
        assert not node.has(private.sha256)
        with pytest.raises(BlobNotFoundError):
            node.path(private.sha256)
        assert node.has(shared.sha256)
        assert await node.delete(shared.sha256) is False
    assert node.has(shared.sha256)
    assert await node.delete(shared.sha256) is True
    assert not node.has(shared.sha256)


async def test_a_scoped_delete_keeps_the_file_while_another_record_remains(node):
    with tenant_scope("t1"):
        ref = await node.put(b"both")
    with tenant_scope("t2"):
        await node.put(b"both")
    with tenant_scope("t1"):
        assert await node.delete(ref.sha256) is True
    with tenant_scope("t2"):
        assert node.has(ref.sha256)
    assert await node.delete(ref.sha256) is True
    assert not node.has(ref.sha256)


async def test_malformed_digests_are_refused(node):
    with pytest.raises(ValueError):
        node.has("ABC")
    with pytest.raises(ValueError):
        node.path("ABC")
    with pytest.raises(ValueError):
        await node.delete("ABC")


async def test_concurrent_puts_of_the_same_bytes_keep_one_object_and_one_record(node):
    import asyncio

    refs = await asyncio.gather(*(node.put(b"same" * 1000) for _ in range(5)))
    assert len(set(refs)) == 1
    assert node.has(refs[0].sha256)


@pytest.fixture
async def started(tmp_path):
    app = make_app(tmp_path, "guard", network=make_network())
    provision(app, new_network_seed())
    await start_node(app)
    try:
        yield app
    finally:
        await stop_node(app)


def blob_state(app) -> tuple[int, list[str]]:
    with app.database_runtime.session_local() as session:
        records = session.execute(select(func.count()).select_from(BLOBS_TABLE)).scalar_one()
    objects = [
        path.name
        for path in (app.network.blobs.store.root / "objects").rglob("*")
        if path.is_file()
    ]
    return records, objects


async def test_blob_writes_refuse_an_open_write_transaction(started):
    blobs = started.network.api.blobs
    held = await blobs.put(b"held")
    before = blob_state(started)
    with started.database_runtime.session_local() as session:
        session.add(NetNote(title="x"))
        session.flush()
        with Session.use(session):
            for call in (
                lambda: blobs.put(b"new"),
                lambda: blobs.fetch(ref_of(b"far")),
                lambda: blobs.delete(held.sha256),
            ):
                begun = time.monotonic()
                with pytest.raises(NetworkTransactionError):
                    await call()
                assert time.monotonic() - begun < 1
            assert blobs.has(held.sha256)
            assert blobs.path(held.sha256).read_bytes() == b"held"
        session.rollback()
    assert blob_state(started) == before


async def test_blob_writes_run_after_the_request_commits(started):
    blobs = started.network.api.blobs
    with started.database_runtime.session_local() as session:
        session.add(NetNote(title="x"))
        session.flush()
        with Session.use(session):
            session.commit()
            assert await blobs.put(b"after") == ref_of(b"after")


async def test_blob_writes_run_after_a_read_only_request(started):
    blobs = started.network.api.blobs
    with started.database_runtime.session_local() as session:
        session.execute(text("SELECT 1")).all()
        with Session.use(session):
            assert await blobs.put(b"read only") == ref_of(b"read only")


def pinned_state(app) -> dict[str, bool]:
    with app.database_runtime.session_local() as session:
        return {row.tenant: bool(row.pinned) for row in session.execute(select(BLOBS_TABLE)).all()}


async def test_pin_and_unpin_change_the_visible_records_only(started):
    blobs = started.network.api.blobs
    with tenant_scope("t1"):
        ref = await blobs.put(b"pin me")
    with tenant_scope("t2"):
        await blobs.put(b"pin me")
    await blobs.put(b"pin me")
    with tenant_scope("t1"):
        await blobs.pin(ref.sha256)
    assert pinned_state(started) == {"": True, "t1": True, "t2": False}
    with tenant_scope("t1"):
        await blobs.unpin(ref.sha256)
    assert pinned_state(started) == {"": False, "t1": False, "t2": False}
    await blobs.pin(ref.sha256)
    assert pinned_state(started) == {"": True, "t1": False, "t2": False}


async def test_pin_of_an_unknown_blob_raises_not_found(started):
    blobs = started.network.api.blobs
    with pytest.raises(BlobNotFoundError):
        await blobs.pin(ref_of(b"nothing").sha256)
    with pytest.raises(BlobNotFoundError):
        await blobs.unpin(ref_of(b"nothing").sha256)
    with tenant_scope("t2"):
        private = await blobs.put(b"private")
    with tenant_scope("t1"):
        with pytest.raises(BlobNotFoundError):
            await blobs.pin(private.sha256)
    with pytest.raises(ValueError):
        await blobs.pin("ABC")


async def test_pin_refuses_an_open_write_transaction(started):
    blobs = started.network.api.blobs
    held = await blobs.put(b"held")
    with started.database_runtime.session_local() as session:
        session.add(NetNote(title="x"))
        session.flush()
        with Session.use(session):
            for call in (lambda: blobs.pin(held.sha256), lambda: blobs.unpin(held.sha256)):
                with pytest.raises(NetworkTransactionError):
                    await call()
        session.rollback()
    assert pinned_state(started) == {"": False}


OTHER_NODE = "e" * 64


def hold_elsewhere(app, ref: BlobRef, tenant: str | None = None) -> None:
    """Record that another node holds ``ref``, as a replicated holder row does."""

    with applying(), app.database_runtime.session_local() as session:
        session.execute(
            BLOB_HOLDERS_TABLE.insert().values(
                id=f"{OTHER_NODE[:8]}-{ref.sha256[:20]}",
                node_id=OTHER_NODE,
                sha256=ref.sha256,
                tenant=tenant,
                size=ref.size,
            )
        )
        session.commit()


def objects_of(app) -> set[str]:
    return {
        path.name
        for path in (app.network.blobs.store.root / "objects").rglob("*")
        if path.is_file()
    }


async def put_aged(app, data: bytes, age: float, tenant: str | None = None) -> BlobRef:
    with tenant_scope(tenant) if tenant else nullcontext():
        ref = await app.network.api.blobs.put(data)
    with app.database_runtime.session_local() as session:
        session.execute(
            update(BLOBS_TABLE)
            .where(BLOBS_TABLE.c.sha256 == ref.sha256)
            .values(recorded_at=time.time() - age)
        )
        session.commit()
    return ref


async def test_collection_deletes_the_oldest_unpinned_blob_held_elsewhere(started):
    old = await put_aged(started, b"o" * 100, 300, "t1")
    new = await put_aged(started, b"n" * 100, 100)
    hold_elsewhere(started, old, "t1")
    hold_elsewhere(started, new)
    assert await started.network.blobs.collect_garbage(150) == 100
    assert objects_of(started) == {new.sha256}
    with started.database_runtime.session_local() as session:
        assert {row.sha256 for row in session.execute(select(BLOBS_TABLE))} == {new.sha256}
        holders = {row.sha256 for row in session.execute(select(BLOB_HOLDERS_TABLE))}
        assert old.sha256 not in {
            row.sha256
            for row in session.execute(select(BLOB_HOLDERS_TABLE))
            if row.node_id == started.network.node_id
        }
        assert holders == {old.sha256, new.sha256}


async def test_collection_keeps_pinned_blobs_and_blobs_held_only_here(started):
    pinned = await put_aged(started, b"p" * 100, 400)
    only_here = await put_aged(started, b"h" * 100, 300)
    collectable = await put_aged(started, b"c" * 100, 100)
    for ref in (pinned, collectable):
        hold_elsewhere(started, ref)
    await started.network.api.blobs.pin(pinned.sha256)
    assert await started.network.blobs.collect_garbage(1) == 100
    assert objects_of(started) == {pinned.sha256, only_here.sha256}
    assert await started.network.blobs.collect_garbage(1) == 0


async def test_collection_needs_a_holder_that_serves_the_tenant_of_each_record(started):
    other_tenant = await put_aged(started, b"a" * 100, 300, "t1")
    hold_elsewhere(started, other_tenant, "t2")
    global_here = await put_aged(started, b"g" * 100, 200)
    hold_elsewhere(started, global_here, "t1")
    global_elsewhere = await put_aged(started, b"e" * 100, 100, "t1")
    hold_elsewhere(started, global_elsewhere)
    # A t1 reader cannot read a t2 record, and only a record without a tenant serves every
    # tenant: only the blob held elsewhere without a tenant may go.
    assert await started.network.blobs.collect_garbage(1) == 100
    assert objects_of(started) == {other_tenant.sha256, global_here.sha256}


async def test_collection_stops_once_usage_is_under_the_limit(started):
    refs = [await put_aged(started, bytes([index]) * 100, 500 - index * 100) for index in range(4)]
    for ref in refs:
        hold_elsewhere(started, ref)
    assert await started.network.blobs.collect_garbage(1_000) == 0
    assert started.network.blobs.store.usage() == 400
    assert await started.network.blobs.collect_garbage(250) == 200
    assert objects_of(started) == {refs[2].sha256, refs[3].sha256}
    assert started.network.blobs.store.usage() == 200


def record_threads(monkeypatch, store) -> list[int]:
    threads: list[int] = []
    for name in ("record", "forget"):
        original = getattr(store, name)

        def wrapper(*args, _original=original):
            threads.append(threading.get_ident())
            return _original(*args)

        monkeypatch.setattr(store, name, wrapper)
    return threads


async def test_put_and_delete_write_their_records_off_the_event_loop(started, monkeypatch):
    blobs = started.network.api.blobs
    threads = record_threads(monkeypatch, started.network.blobs.store)
    ref = await blobs.put(b"threaded")
    assert await blobs.delete(ref.sha256)
    assert len(threads) == 2
    assert threading.get_ident() not in threads
