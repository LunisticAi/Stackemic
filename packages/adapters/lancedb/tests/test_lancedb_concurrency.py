"""Concurrency contract of the LanceDB backend.

Reads take no lock. Writes serialize per table. A fake database lets each test block a call
inside the "database" and observe what other calls do meanwhile.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pyarrow as pa
import pytest
from stackemic.adapters.lancedb import backend as backend_module
from stackemic.adapters.lancedb.backend import LanceDBVectorBackend
from stackemic.vectors.backend import VectorIndexNotFoundError
from stackemic.vectors.model import Vector, VectorModel
from stackemic.vectors.query import VectorQuery

_WAIT = 5.0


class Doc(VectorModel):
    __tablename__ = "docs"

    id: str
    embedding: Vector[2]


class OtherDoc(VectorModel):
    __tablename__ = "other_docs"

    id: str
    embedding: Vector[2]


def _schema() -> pa.Schema:
    return pa.schema(
        [pa.field("embedding", pa.list_(pa.float32(), 2)), pa.field("id", pa.string())]
    ).with_metadata({"metric": "cosine"})


class _Builder:
    """Search builder whose ``to_list`` runs a hook, then returns one row."""

    def __init__(self, hook: Any = None) -> None:
        self._hook = hook

    def __getattr__(self, name: str) -> Any:
        if name in {"where", "select", "limit", "offset", "distance_type", "vector", "text"}:
            return lambda *args, **kwargs: self
        raise AttributeError(name)

    def to_list(self) -> list[dict[str, Any]]:
        if self._hook is not None:
            self._hook()
        return [{"id": "doc-1", "_distance": 0.1}]


def _table(hook: Any = None) -> MagicMock:
    table = MagicMock()
    table.schema = _schema()
    table.search.side_effect = lambda *args, **kwargs: _Builder(hook)
    return table


def _db(tables: dict[str, MagicMock]) -> MagicMock:
    db = MagicMock()
    db.list_tables.return_value = SimpleNamespace(tables=list(tables), page_token=None)

    def open_table(name: str) -> MagicMock:
        if name not in tables:
            raise ValueError(f"Table '{name}' was not found")
        return tables[name]

    db.open_table.side_effect = open_table
    return db


def _query() -> VectorQuery:
    return VectorQuery.from_model(Doc).semantic([1.0, 2.0])


@pytest.mark.asyncio
async def test_two_queries_run_at_the_same_time() -> None:
    barrier = threading.Barrier(2, timeout=_WAIT)
    backend = LanceDBVectorBackend(db=_db({"docs": _table(barrier.wait)}))

    first, second = await asyncio.gather(backend.query(_query()), backend.query(_query()))

    assert first.total == second.total == 1


@pytest.mark.asyncio
async def test_a_query_is_not_blocked_by_a_write_to_the_same_table() -> None:
    entered = threading.Event()
    release = threading.Event()
    table = _table()

    def blocked_delete(_filter: str) -> None:
        entered.set()
        release.wait(_WAIT)

    table.delete.side_effect = blocked_delete
    backend = LanceDBVectorBackend(db=_db({"docs": table}))

    write = asyncio.create_task(backend.delete_vectors("docs", ["a"]))
    assert await asyncio.to_thread(entered.wait, _WAIT)
    try:
        result = await asyncio.wait_for(backend.query(_query()), timeout=2)
    finally:
        release.set()
    await write

    assert result.total == 1


@pytest.mark.asyncio
async def test_writes_to_one_table_run_one_at_a_time() -> None:
    active = 0
    peak = 0
    guard = threading.Lock()
    table = _table()

    def slow_delete(_filter: str) -> None:
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with guard:
            active -= 1

    table.delete.side_effect = slow_delete
    backend = LanceDBVectorBackend(db=_db({"docs": table}))

    await asyncio.gather(*(backend.delete_vectors("docs", [str(i)]) for i in range(4)))

    assert peak == 1


@pytest.mark.asyncio
async def test_writes_to_different_tables_run_at_the_same_time() -> None:
    barrier = threading.Barrier(2, timeout=_WAIT)
    docs = _table()
    others = _table()
    docs.delete.side_effect = lambda _filter: barrier.wait()
    others.delete.side_effect = lambda _filter: barrier.wait()
    backend = LanceDBVectorBackend(db=_db({"docs": docs, "other_docs": others}))

    await asyncio.gather(
        backend.delete_vectors("docs", ["a"]),
        backend.delete_vectors("other_docs", ["b"]),
    )

    docs.delete.assert_called_once()
    others.delete.assert_called_once()


@pytest.mark.asyncio
async def test_optimize_excludes_a_write_to_the_same_table() -> None:
    entered = threading.Event()
    release = threading.Event()
    table = _table()
    table.optimize.side_effect = lambda *args, **kwargs: (entered.set(), release.wait(_WAIT))
    backend = LanceDBVectorBackend(db=_db({"docs": table}))

    optimize = asyncio.create_task(backend.optimize_index("docs"))
    assert await asyncio.to_thread(entered.wait, _WAIT)
    delete = asyncio.create_task(backend.delete_vectors("docs", ["a"]))
    await asyncio.sleep(0.2)
    waited = not table.delete.called
    release.set()
    await asyncio.gather(optimize, delete)

    assert waited
    table.delete.assert_called_once()


def test_concurrent_first_use_connects_once(monkeypatch: pytest.MonkeyPatch) -> None:
    connects: list[str] = []

    def slow_connect(uri: str, **kwargs: Any) -> MagicMock:
        connects.append(uri)
        time.sleep(0.05)
        return MagicMock()

    monkeypatch.setattr(backend_module._LazyLanceDB, "connect", staticmethod(slow_connect))
    backend = LanceDBVectorBackend(uri="memory://x")
    results: list[Any] = []
    threads = [
        threading.Thread(target=lambda: results.append(backend._ensure_connected()))
        for _ in range(8)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=_WAIT)

    assert connects == ["memory://x"]
    assert len({id(item) for item in results}) == 1


@pytest.mark.asyncio
async def test_a_query_opens_the_table_once_and_neither_lists_nor_counts() -> None:
    table = _table()
    db = _db({"docs": table})
    backend = LanceDBVectorBackend(db=db)

    await backend.query(_query())

    assert db.open_table.call_count == 1
    table.count_rows.assert_not_called()
    db.list_tables.assert_not_called()


@pytest.mark.asyncio
async def test_a_batch_query_opens_the_table_once_and_neither_lists_nor_counts() -> None:
    table = _table()
    table.search.side_effect = None
    table.search.return_value = _BatchBuilder()
    db = _db({"docs": table})
    backend = LanceDBVectorBackend(db=db)

    await backend.query_many([_query(), _query()])

    assert db.open_table.call_count == 1
    table.count_rows.assert_not_called()
    db.list_tables.assert_not_called()


class _BatchBuilder(_Builder):
    def to_list(self) -> list[dict[str, Any]]:
        return [
            {"id": "doc-1", "_distance": 0.1, "query_index": 0},
            {"id": "doc-1", "_distance": 0.1, "query_index": 1},
        ]


@pytest.mark.asyncio
async def test_a_missing_table_is_mapped_from_the_open_error() -> None:
    db = _db({})
    backend = LanceDBVectorBackend(db=db)

    with pytest.raises(VectorIndexNotFoundError) as single:
        await backend.query(_query())
    with pytest.raises(VectorIndexNotFoundError) as batch:
        await backend.query_many([_query(), _query()])

    assert single.value.index_name == "docs"
    assert batch.value.index_name == "docs"


@pytest.mark.asyncio
async def test_a_query_that_races_a_create_raises_index_not_found() -> None:
    db = _db({})
    # Another task creates the table after the open call fails and before the table list is read.
    db.list_tables.return_value = SimpleNamespace(tables=["app_docs", "docs"], page_token=None)

    with pytest.raises(VectorIndexNotFoundError) as plain:
        await LanceDBVectorBackend(db=db).query(_query())
    with pytest.raises(VectorIndexNotFoundError) as prefixed:
        await LanceDBVectorBackend(db=db, table_prefix="app_").query(_query())

    assert plain.value.index_name == "docs"
    assert prefixed.value.index_name == "docs"


@pytest.mark.asyncio
async def test_a_query_that_races_a_drop_raises_index_not_found() -> None:
    tables = {"docs": _table()}
    db = _db(tables)

    def dropped() -> None:
        tables.clear()
        db.list_tables.return_value = SimpleNamespace(tables=[], page_token=None)
        raise RuntimeError("lance error: data file not found")

    tables["docs"] = _table(dropped)
    backend = LanceDBVectorBackend(db=db)

    with pytest.raises(VectorIndexNotFoundError):
        await backend.query(_query())


def _listed_before_it_opens() -> LanceDBVectorBackend:
    """A backend whose table is in the table list, but cannot be opened yet."""

    db = _db({})
    db.table_names.return_value = ["docs"]
    return LanceDBVectorBackend(db=db)


@pytest.mark.asyncio
async def test_a_read_during_the_creation_of_a_table_raises_index_not_found() -> None:
    backend = _listed_before_it_opens()

    with pytest.raises(VectorIndexNotFoundError):
        await backend.query(_query())
    with pytest.raises(VectorIndexNotFoundError):
        await backend.query_many([_query(), _query()])
    with pytest.raises(VectorIndexNotFoundError):
        await backend.get_index_info("docs")
    with pytest.raises(VectorIndexNotFoundError):
        await backend.scan_rows(
            "docs", filters={}, fields=["id"], page_size=10, cursor=None, snapshot=None
        )
    assert await backend.list_indexes() == []


@pytest.mark.asyncio
async def test_a_damaged_table_keeps_its_error(tmp_path) -> None:
    await LanceDBVectorBackend(uri=str(tmp_path)).create_index("docs", 2, "cosine")
    for manifest in (tmp_path / "docs.lance/_versions").iterdir():
        manifest.write_bytes(b"broken")

    with pytest.raises(RuntimeError, match="sufficient data"):
        await LanceDBVectorBackend(uri=str(tmp_path)).query(_query())


@pytest.mark.asyncio
async def test_a_query_failure_on_a_live_table_keeps_its_error() -> None:
    def broken() -> None:
        raise RuntimeError("lance error: out of memory")

    backend = LanceDBVectorBackend(db=_db({"docs": _table(broken)}))

    with pytest.raises(RuntimeError, match="out of memory"):
        await backend.query(_query())


@pytest.mark.asyncio
async def test_real_table_serves_parallel_queries_while_it_deletes_and_upserts(tmp_path) -> None:
    backend = LanceDBVectorBackend(uri=str(tmp_path / "lancedb"))
    await backend.create_index("docs", 2, "cosine", vector_column="embedding")
    rows = [{"id": f"d{i}", "embedding": [1.0, float(i + 1)]} for i in range(300)]
    await backend.upsert_vectors("docs", rows)

    async def read() -> int:
        return (await backend.query(_query().limit(5))).total

    async def write() -> None:
        for batch in range(5):
            await backend.delete_vectors("docs", [f"d{batch * 10 + i}" for i in range(10)])
            await backend.upsert_vectors("docs", [{"embedding": [1.0, 2.0], "id": f"n{batch}"}])

    results = await asyncio.gather(write(), *(read() for _ in range(24)))

    assert results[1:] == [5] * 24
    assert backend.table("docs").count_rows() == 300 - 50 + 5
