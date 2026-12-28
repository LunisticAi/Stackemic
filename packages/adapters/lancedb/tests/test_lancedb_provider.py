from __future__ import annotations

from datetime import timedelta

import lancedb
import pytest
from stackemic.adapters.lancedb import LanceDB


@pytest.mark.parametrize(
    "uri", ["db://project", "s3://bucket/path", "gs://bucket/path", "az://c/p"]
)
def test_a_remote_uri_gets_no_read_consistency_interval(uri):
    assert "read_consistency_interval" not in LanceDB()._connect_kwargs(uri)


def test_a_local_uri_reads_every_new_version(tmp_path):
    assert LanceDB()._connect_kwargs(str(tmp_path))["read_consistency_interval"] == timedelta(0)


def test_an_open_table_handle_sees_a_row_written_through_another_connection(tmp_path):
    backend = LanceDB(uri=str(tmp_path)).build_vector_backend(files=None).backend
    first = backend._ensure_connected()
    first.create_table(
        "rows", data=[{"id": "1", "vector": [0.0, 1.0]}, {"id": "2", "vector": [1.0, 0.0]}]
    )
    handle = first.open_table("rows")
    assert handle.count_rows() == 2
    other = lancedb.connect(str(tmp_path))
    other.open_table("rows").add([{"id": "3", "vector": [1.0, 1.0]}])
    assert handle.count_rows() == 3


def _run_from_two_loops(backend, first_call, second_call) -> list[str]:
    """Start two calls on two threads, each with its own event loop. The first starts earlier."""

    import asyncio
    import threading
    import time

    finished: list[str] = []

    def run(name: str, call) -> None:
        finished.append(asyncio.run(call()) + name)

    first = threading.Thread(target=run, args=("-a", first_call))
    second = threading.Thread(target=run, args=("-b", second_call))
    first.start()
    time.sleep(0.1)
    second.start()
    first.join(timeout=10)
    second.join(timeout=10)
    return finished


def test_a_read_from_one_event_loop_does_not_wait_for_a_write_from_another(tmp_path):
    """Routes and the node network use one backend from different loops: none may hang."""

    import time

    backend = LanceDB(uri=str(tmp_path)).build_vector_backend(files=None).backend

    def slow_write() -> str:
        time.sleep(0.4)
        return "slow"

    finished = _run_from_two_loops(
        backend,
        lambda: backend._run_exclusive("rows", slow_write),
        lambda: backend._run_sync(lambda: "fast"),
    )

    assert finished == ["fast-b", "slow-a"]


def test_writes_to_one_table_from_different_event_loops_run_one_after_the_other(tmp_path):
    import time

    backend = LanceDB(uri=str(tmp_path)).build_vector_backend(files=None).backend
    order: list[str] = []

    def slow_write() -> str:
        order.append("a-start")
        time.sleep(0.4)
        order.append("a-end")
        return "slow"

    def fast_write() -> str:
        order.append("b-start")
        return "fast"

    finished = _run_from_two_loops(
        backend,
        lambda: backend._run_exclusive("rows", slow_write),
        lambda: backend._run_exclusive("rows", fast_write),
    )

    assert order == ["a-start", "a-end", "b-start"]
    assert sorted(finished) == ["fast-b", "slow-a"]


@pytest.mark.parametrize(
    ("distance", "expected"), [(-1.2e-7, 1.0), (2.0000002, -1.0), (0.25, 0.75)]
)
def test_a_cosine_score_stays_in_range_when_float32_distance_rounds_past_it(distance, expected):
    """Searching a stored vector with itself gives a distance of about -1e-7 in float32."""

    from stackemic.vectors.toolkit import semantic_score

    score, kind = semantic_score(distance, "cosine")
    assert score == pytest.approx(expected) and -1.0 <= score <= 1.0
    assert kind == "cosine_similarity"
