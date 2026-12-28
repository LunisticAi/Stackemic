from __future__ import annotations

import asyncio
import multiprocessing
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from stackemic.adapters.sqlite_vectors import text
from stackemic.adapters.sqlite_vectors.backend import SQLiteVectorBackend
from stackemic.adapters.sqlite_vectors.filters import compile_filters
from stackemic.adapters.sqlite_vectors.store import _prepare, load_index
from stackemic.vectors import Vector, VectorError, VectorModel
from stackemic.vectors.backend import VectorSearchError, VectorSearchModeError
from stackemic.vectors.query import VectorQuery


class Item(VectorModel):
    __tablename__ = "items"

    id: str
    text: str
    vector: Vector[2]


def _row(number: int, words: str = "some words") -> dict[str, Any]:
    return {"id": str(number), "text": words, "vector": [1.0, float(number)]}


async def _items(backend: SQLiteVectorBackend, count: int = 3) -> None:
    await backend.create_index("items", 2, schema_fields=[{"name": "text", "type": "str"}])
    await backend.ensure_fts_index("items", "text")
    await backend.upsert_vectors("items", [_row(number) for number in range(count)])


async def _count(backend: SQLiteVectorBackend) -> int:
    return (await backend.get_index_info("items")).vector_count


def _rows_on_disk(backend: SQLiteVectorBackend) -> tuple[int, int]:
    with closing(sqlite3.connect(backend.path)) as connection, connection:
        return tuple(
            connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("v1_rows", "v1_vectors")
        )


async def test_the_file_uses_wal_and_keeps_its_rows(backend: SQLiteVectorBackend) -> None:
    await _items(backend)
    backend.close()

    with closing(sqlite3.connect(backend.path)) as connection, connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert await _count(SQLiteVectorBackend(backend.path)) == 3


async def test_the_application_database_is_refused_and_stays_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "app.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE vendors (id INTEGER)")
    before = path.read_bytes()

    with pytest.raises(VectorError, match="holds vendors.*never the application database"):
        await SQLiteVectorBackend(path).create_index("items", 2)
    assert path.read_bytes() == before

    path.write_bytes(b"not a database" * 100)
    with pytest.raises(VectorError, match="is not a SQLite vector store"):
        await SQLiteVectorBackend(path).list_indexes()


async def test_a_store_that_gained_application_tables_is_refused(
    backend: SQLiteVectorBackend,
) -> None:
    await _items(backend)
    with closing(sqlite3.connect(backend.path)) as connection, connection:
        connection.execute("CREATE TABLE vendors (id INTEGER)")

    with pytest.raises(VectorError, match="holds vendors"):
        await SQLiteVectorBackend(backend.path).list_indexes()


async def test_a_newer_layout_is_refused(backend: SQLiteVectorBackend) -> None:
    await _items(backend)
    with closing(sqlite3.connect(backend.path)) as connection, connection:
        connection.execute("PRAGMA user_version=99")

    with pytest.raises(VectorError, match="has layout 99"):
        await SQLiteVectorBackend(backend.path).list_indexes()


async def test_health_reports_a_file_that_does_not_open(tmp_path: Path) -> None:
    good = await SQLiteVectorBackend(tmp_path / "vectors.db").health()
    bad = await SQLiteVectorBackend(tmp_path).health()

    assert (good["status"], good["index_names"]) == ("connected", [])
    assert (bad["status"], bad["connected"]) == ("error", False)


async def test_replaced_rows_stay_for_the_retention_and_then_leave_the_file(tmp_path: Path) -> None:
    kept = SQLiteVectorBackend(tmp_path / "kept.db")
    await _items(kept)
    await kept.upsert_vectors("items", [_row(0), _row(1)])
    assert _rows_on_disk(kept) == (5, 5)
    await kept.optimize_index("items")
    assert _rows_on_disk(kept) == (5, 5)
    await kept.optimize_index("items", cleanup_older_than=timedelta(0))
    assert _rows_on_disk(kept) == (3, 3)

    short = SQLiteVectorBackend(tmp_path / "short.db", snapshot_retention=timedelta(0))
    await _items(short)
    await short.upsert_vectors("items", [_row(0), _row(1)])
    assert _rows_on_disk(short) == (3, 3)


async def test_optimize_returns_free_space_to_the_file_system(backend: SQLiteVectorBackend) -> None:
    await _items(backend, 0)
    await backend.upsert_vectors("items", [_row(number, "word " * 200) for number in range(5_000)])
    await backend.delete_vectors("items", [str(number) for number in range(5_000)])

    def pages() -> int:
        with closing(sqlite3.connect(backend.path)) as connection, connection:
            return int(connection.execute("PRAGMA page_count").fetchone()[0])

    before = pages()
    await backend.optimize_index("items", cleanup_older_than=timedelta(0))
    assert pages() < before / 4


async def test_a_large_index_is_purged_completely(backend: SQLiteVectorBackend) -> None:
    await _items(backend, 0)
    rows = [_row(number) for number in range(12_000)]
    await backend.upsert_vectors("items", rows)
    await backend.upsert_vectors("items", rows)

    await backend.optimize_index("items", cleanup_older_than=timedelta(0))

    assert _rows_on_disk(backend) == (12_000, 12_000)
    assert await _count(backend) == 12_000


async def test_a_failed_batch_leaves_no_row_and_no_text(backend: SQLiteVectorBackend) -> None:
    await _items(backend)

    def rows() -> Any:
        for number in range(1_500):
            yield _row(number, "partial")
        raise RuntimeError("source failed")

    with pytest.raises(RuntimeError, match="source failed"):
        await backend.upsert_vectors("items", rows())

    assert await _count(backend) == 3 and _rows_on_disk(backend) == (3, 3)
    found = await backend.query(VectorQuery.from_model(Item).fts("partial"))
    assert found.results == []


async def test_the_last_row_of_a_repeated_key_wins(backend: SQLiteVectorBackend) -> None:
    await _items(backend, 0)
    rows = [_row(number % 700, f"take{number // 700}") for number in range(2_100)]

    assert await backend.upsert_vectors("items", rows) == 2_100

    assert await _count(backend) == 700
    query = VectorQuery.from_model(Item).limit(1_000)
    assert len((await backend.query(query.fts("take2"))).results) == 700
    assert (await backend.query(query.fts("take1"))).results == []


@pytest.mark.parametrize("value", [3, True, ["a"]])
async def test_a_value_of_another_type_is_refused(backend: SQLiteVectorBackend, value: Any) -> None:
    await _items(backend)

    with pytest.raises(VectorError, match="Field 'text' .* holds str values"):
        await backend.upsert_vectors("items", [{**_row(1), "text": value}])


async def test_a_field_name_never_reaches_sql(backend: SQLiteVectorBackend) -> None:
    await backend.create_index("odd", 2)
    name = 'x"; DROP TABLE v1_rows; --'
    await backend.upsert_vectors("odd", [{"id": "1", name: "value", "vector": [1.0, 0.0]}])

    page = await backend.scan_rows(
        "odd", filters={name: "value"}, fields=[name], page_size=5, cursor=None, snapshot=None
    )
    assert page.items == [{name: "value"}]


async def test_fuzzy_search_is_a_typed_error(backend: SQLiteVectorBackend) -> None:
    await _items(backend)

    with pytest.raises(VectorSearchModeError, match="do not support fuzzy search") as caught:
        await backend.query(VectorQuery.from_model(Item).fuzzy("wrds", field="text"))
    assert caught.value.status == 422


async def test_full_text_search_needs_its_index_and_accepts_any_text(
    backend: SQLiteVectorBackend,
) -> None:
    await backend.create_index("items", 2, schema_fields=[("text", "str"), ("rank", "int")])
    await backend.upsert_vectors("items", [{**_row(1, "Déjà vu: the foo_bar-baz"), "rank": 1}])
    query = VectorQuery.from_model(Item)
    with pytest.raises(VectorSearchError, match="no full-text index"):
        await backend.query(query.fts("vu"))
    with pytest.raises(VectorError, match="must hold text"):
        await backend.ensure_fts_index("items", "rank")

    await backend.ensure_fts_index("items", "text", stem=False)

    for words in ("deja", "BAZ", 'vu" OR "x', "foo_bar", "NEAR(vu"):
        assert len((await backend.query(query.fts(words))).results) == 1, words
    for words in ("", "* ( )", "missing"):
        assert (await backend.query(query.fts(words))).results == [], words


def test_full_text_options_are_checked() -> None:
    assert text.tokenizer({"stem": True, "ascii_folding": False}) == (
        "porter unicode61 remove_diacritics 0"
    )
    assert text.tokenizer({"language": "English"}) == "unicode61 remove_diacritics 2"
    for options in ({"language": "French"}, {"base_tokenizer": "ngram"}, {"other": 1}):
        with pytest.raises(VectorError, match="do not support"):
            text.tokenizer(options)


async def test_a_filter_uses_its_index(backend: SQLiteVectorBackend) -> None:
    await backend.create_index("paths", 2, schema_fields=[("path", "str")])
    with closing(sqlite3.connect(backend.path)) as connection:
        index = load_index(connection, "paths")
    condition, values = compile_filters(index, {"path": {"$prefix": "docs/"}})

    def plan() -> str:
        with closing(sqlite3.connect(backend.path)) as connection, connection:
            return str(
                connection.execute(
                    f"EXPLAIN QUERY PLAN SELECT r.pk FROM v1_rows r WHERE r._to IS NULL"
                    f" AND {condition}",
                    values,
                ).fetchall()
            )

    assert "SCAN r" in plan()
    await backend.ensure_filter_indexes("paths", {"path": "btree"})
    assert "USING COVERING INDEX v1_x" in plan()


async def test_work_runs_outside_the_event_loop(
    backend: SQLiteVectorBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads = set()
    original = backend._store._connection

    def record() -> Any:
        threads.add(threading.get_ident())
        return original()

    monkeypatch.setattr(backend._store, "_connection", record)
    await _items(backend)
    await backend.query(VectorQuery.from_model(Item).semantic([1.0, 0.0]))
    await backend.delete_vectors("items", ["1"])
    await backend.optimize_index("items", cleanup_older_than=timedelta(0))
    await backend.scan_rows("items", filters={}, fields=[], page_size=1, cursor=None, snapshot=None)
    await backend.delete_index("items")

    assert threads and threading.get_ident() not in threads


async def test_threads_read_and_write_one_backend(backend: SQLiteVectorBackend) -> None:
    await _items(backend, 0)
    query = VectorQuery.from_model(Item).semantic([1.0, 0.0]).limit(100)

    async def write(worker: int) -> None:
        for number in range(10):
            await backend.upsert_vectors("items", [_row(worker * 10 + number)])

    async def read() -> None:
        for _ in range(20):
            ids = [result.id for result in (await backend.query(query)).results]
            assert len(ids) == len(set(ids))

    await asyncio.gather(*(write(worker) for worker in range(6)), *(read() for _ in range(6)))

    assert await _count(backend) == 60


def _read_in_a_process(path: str, stop: Any, ready: Any, result: Any) -> None:
    """Every read must see whole batches: each batch rewrites the 200 rows with one text."""

    async def main() -> tuple[int, set[int]]:
        backend = SQLiteVectorBackend(path)
        query = VectorQuery.from_model(Item).semantic([1.0, 0.0]).limit(500)
        reads, versions = 0, set()
        while not stop.is_set() or reads < 3:
            texts = [item.metadata["text"] for item in (await backend.query(query)).results]
            assert len(texts) == 200 and len(set(texts)) == 1, sorted(set(texts))
            versions.add(int(texts[0]))
            reads += 1
            ready.set()
        return reads, versions

    try:
        reads, versions = asyncio.run(main())
        result.put((reads, len(versions)))
    except BaseException as exc:
        ready.set()
        result.put(repr(exc))


async def test_two_processes_read_while_one_writes(tmp_path: Path) -> None:
    path = tmp_path / "vectors.db"
    backend = SQLiteVectorBackend(path)
    await _items(backend, 0)

    async def write(version: int) -> None:
        await backend.upsert_vectors("items", [_row(number, str(version)) for number in range(200)])

    await write(0)
    context = multiprocessing.get_context("spawn")
    stop, result = context.Event(), context.Queue()
    ready = [context.Event(), context.Event()]
    readers = [
        context.Process(target=_read_in_a_process, args=(str(path), stop, event, result))
        for event in ready
    ]
    for reader in readers:
        reader.start()
    try:
        for event in ready:
            assert await asyncio.to_thread(event.wait, 60)
        for version in range(1, 40):
            await write(version)
    finally:
        stop.set()
    outcomes = [await asyncio.to_thread(result.get, True, 60) for _ in readers]
    for reader in readers:
        reader.join(60)

    for outcome in outcomes:
        assert isinstance(outcome, tuple), outcome
        reads, versions = outcome
        assert reads >= 3 and versions >= 2


def test_processes_that_start_together_create_one_store(tmp_path: Path) -> None:
    script = textwrap.dedent(
        """
        import asyncio, sys
        from stackemic.adapters.sqlite_vectors.backend import SQLiteVectorBackend
        backend = SQLiteVectorBackend(sys.argv[1])
        asyncio.run(backend.create_index("index_" + sys.argv[2], 2))
        """
    )
    path = tmp_path / "vectors.db"
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(path), str(number)])
        for number in range(5)
    ]
    assert [process.wait(60) for process in processes] == [0] * 5

    infos = asyncio.run(SQLiteVectorBackend(path).list_indexes())
    assert [info.name for info in infos] == [f"index_{number}" for number in range(5)]


def test_a_store_that_another_process_creates_during_the_check_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "vectors.db"

    class SlowConnection(sqlite3.Connection):
        created = False

        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            cursor = super().execute(sql, *args)
            if "application_id" in sql and not SlowConnection.created:
                SlowConnection.created = True
                asyncio.run(SQLiteVectorBackend(path).create_index("other", 2))
            return cursor

    sqlite3.connect(path).execute("PRAGMA journal_mode=WAL").connection.close()
    connection = sqlite3.connect(path, isolation_level=None, factory=SlowConnection)
    try:
        _prepare(connection, path)
        assert SlowConnection.created
        assert not connection.in_transaction
    finally:
        connection.close()
    [info] = asyncio.run(SQLiteVectorBackend(path).list_indexes())
    assert info.name == "other"


async def test_a_write_waits_for_the_writer_of_another_process(
    backend: SQLiteVectorBackend,
) -> None:
    await _items(backend)
    blocker = sqlite3.connect(backend.path, isolation_level=None, check_same_thread=False)
    blocker.execute("BEGIN IMMEDIATE")
    write = asyncio.create_task(backend.upsert_vectors("items", [_row(9)]))
    await asyncio.sleep(0.2)
    started = time.monotonic()
    assert not write.done()
    assert await _count(backend) == 3
    assert time.monotonic() - started < 5
    blocker.execute("COMMIT")
    blocker.close()

    assert await write == 1
    assert await _count(backend) == 4
