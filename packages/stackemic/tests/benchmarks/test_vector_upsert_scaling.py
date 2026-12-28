"""Bounded-memory LanceDB vector upsert scaling evidence."""

from __future__ import annotations

import gc
import json
import statistics
import time
import tracemalloc
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from stackemic.adapters.lancedb.backend import LanceDBVectorBackend

_REPORT_PATH = Path("build/benchmarks/vector-upsert-scaling.json")


class _MergeBuilder:
    def __init__(self) -> None:
        self.execute_calls = 0
        self.max_batch_rows = 0

    def when_matched_update_all(self) -> _MergeBuilder:
        return self

    def when_not_matched_insert_all(self) -> _MergeBuilder:
        return self

    def execute(self, batches: Any) -> None:
        self.execute_calls += 1
        for batch in batches:
            self.max_batch_rows = max(self.max_batch_rows, batch.num_rows)


class _Table:
    def __init__(self, dimension: int) -> None:
        self.schema = pa.schema(
            [
                pa.field("vector", pa.list_(pa.float32(), dimension)),
                pa.field("id", pa.string()),
            ]
        ).with_metadata({"metric": "cosine"})
        self.merge = _MergeBuilder()

    def merge_insert(self, *, on: str) -> _MergeBuilder:
        assert on == "id"
        return self.merge

    def add_columns(self, _fields: Any) -> None:
        raise AssertionError("benchmark rows must match the declared schema")


class _Database:
    def __init__(self, table: _Table) -> None:
        self.table = table

    def table_names(self) -> list[str]:
        return ["vectors"]

    def open_table(self, _name: str) -> _Table:
        return self.table


def _record(scenario: str, payload: dict[str, Any]) -> None:
    _REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {}
    if _REPORT_PATH.exists():
        report = json.loads(_REPORT_PATH.read_text(encoding="utf-8"))
    report[scenario] = payload
    _REPORT_PATH.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


async def _run_scenario(row_count: int, dimension: int) -> tuple[int, _Table]:
    table = _Table(dimension)
    backend = LanceDBVectorBackend(
        db=_Database(table),
        upsert_chunk_size=256,
    )
    vector = [1.0, *([0.0] * (dimension - 1))]
    result = await backend.upsert_vectors(
        "vectors",
        (vector for _ in range(row_count)),
    )
    return result, table


@pytest.mark.parametrize("row_count", [1_000, 10_000, 100_000])
@pytest.mark.parametrize("dimension", [384, 1_536])
@pytest.mark.asyncio
async def test_vector_upsert_scaling(row_count: int, dimension: int) -> None:
    sample_count = 2 if row_count == 100_000 else 5
    samples = []
    for _ in range(sample_count):
        start = time.perf_counter()
        result, table = await _run_scenario(row_count, dimension)
        samples.append(time.perf_counter() - start)
        assert result == row_count
        assert table.merge.execute_calls == 1
        assert table.merge.max_batch_rows <= 256

    gc.collect()
    tracemalloc.start()
    base_pool = pa.default_memory_pool()
    proxy_pool = pa.proxy_memory_pool(base_pool)
    pa.set_memory_pool(proxy_pool)
    try:
        result, table = await _run_scenario(row_count, dimension)
        current_bytes, peak_bytes = tracemalloc.get_traced_memory()
        arrow_peak_bytes = proxy_pool.max_memory()
    finally:
        pa.set_memory_pool(base_pool)
        tracemalloc.stop()
    assert result == row_count
    assert table.merge.execute_calls == 1
    assert table.merge.max_batch_rows <= 256

    ordered = sorted(samples)
    p95 = statistics.quantiles(ordered, n=100, method="inclusive")[94]
    _record(
        f"rows_{row_count}_dimensions_{dimension}",
        {
            "p50_ms": statistics.median(ordered) * 1_000,
            "p95_ms": p95 * 1_000,
            "current_bytes": current_bytes,
            "peak_bytes": peak_bytes,
            "arrow_peak_bytes": arrow_peak_bytes,
            "chunk_size": 256,
            "merge_execute_calls": 1,
        },
    )
