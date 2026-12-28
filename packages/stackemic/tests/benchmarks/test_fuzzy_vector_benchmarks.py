"""Fuzzy-index ingestion benchmark for single versus batched writes."""

from __future__ import annotations

import statistics
import time

import pytest
from stackemic.adapters.lancedb.backend import LanceDBVectorBackend
from stackemic.vectors import Vector, VectorModel, VectorSync


class _SearchableBenchmarkRow(VectorModel):
    __tablename__ = "fuzzy_benchmark_rows"
    __vector__ = {
        "fts": {
            "field": "text",
            "fuzziness": 1,
            "index": {"stem": False},
        }
    }

    id: str
    text: str
    embedding: Vector[2]


def _rows(count: int) -> list[_SearchableBenchmarkRow]:
    return [
        _SearchableBenchmarkRow(
            id=str(index),
            text=f"stackemic benchmark document {index}",
            embedding=[float(index), 1.0],
        )
        for index in range(count)
    ]


@pytest.mark.asyncio
@pytest.mark.benchmark
async def test_fuzzy_index_batch_ingestion_avoids_per_row_optimization() -> None:
    sequential_samples: list[float] = []
    batch_samples: list[float] = []

    for _ in range(3):
        sequential_sync = VectorSync(LanceDBVectorBackend(uri="memory://"))
        started = time.perf_counter()
        for row in _rows(10):
            await sequential_sync.add(row)
        sequential_samples.append(time.perf_counter() - started)

        batch_sync = VectorSync(LanceDBVectorBackend(uri="memory://"))
        started = time.perf_counter()
        await batch_sync.add_all(_rows(10))
        batch_samples.append(time.perf_counter() - started)

    sequential_median = statistics.median(sequential_samples)
    batch_median = statistics.median(batch_samples)
    print(
        "fuzzy ingestion median: "
        f"sequential={sequential_median:.6f}s "
        f"batch={batch_median:.6f}s "
        f"ratio={batch_median / sequential_median:.3f}"
    )

    assert batch_median < sequential_median
