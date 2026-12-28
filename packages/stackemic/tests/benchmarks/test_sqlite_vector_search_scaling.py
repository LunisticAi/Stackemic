"""Search time and memory of the SQLite vector backend, with and without a cache that fits."""

from __future__ import annotations

import json
import statistics
import time
import tracemalloc
from pathlib import Path

import numpy as np
import pytest
from stackemic.adapters.sqlite_vectors.backend import SQLiteVectorBackend
from stackemic.vectors import Vector, VectorModel
from stackemic.vectors.query import VectorQuery

_REPORT_PATH = Path("build/benchmarks/sqlite-vector-search-scaling.json")
_DIMENSION = 384
_MIB = 1024 * 1024


class Passage(VectorModel):
    __tablename__ = "passages"

    id: str
    vector: Vector[384]


def _record(scenario: str, payload: dict[str, float]) -> None:
    _REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    report = json.loads(_REPORT_PATH.read_text("utf-8")) if _REPORT_PATH.exists() else {}
    report[scenario] = payload
    _REPORT_PATH.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize("cache_mib", [0, 1_024])
@pytest.mark.parametrize("row_count", [20_000, 100_000])
async def test_sqlite_vector_search_scaling(tmp_path: Path, row_count: int, cache_mib: int) -> None:
    random = np.random.default_rng(1)
    backend = SQLiteVectorBackend(tmp_path / "vectors.db", cache_bytes=cache_mib * _MIB)
    await backend.create_index("passages", _DIMENSION)
    for start in range(0, row_count, 5_000):
        vectors = random.normal(size=(5_000, _DIMENSION)).astype("f4").tolist()
        await backend.upsert_vectors(
            "passages",
            [
                {"id": str(start + number), "vector": vector}
                for number, vector in enumerate(vectors)
            ],
        )
    query = VectorQuery.from_model(Passage).limit(10)
    samples = []

    tracemalloc.start()
    try:
        for vector in random.normal(size=(11, _DIMENSION)).tolist():
            started = time.perf_counter()
            results = await backend.query(query.semantic(vector))
            samples.append((time.perf_counter() - started) * 1_000)
            assert len(results.results) == 10
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    stored = row_count * _DIMENSION * 4
    assert peak < (stored + 96 * _MIB if cache_mib else 96 * _MIB)
    _record(
        f"rows_{row_count}_cache_{cache_mib}_mib",
        {
            "first_ms": samples[0],
            "median_ms": statistics.median(samples[1:]),
            "peak_mib": peak / _MIB,
            "vectors_mib": stored / _MIB,
        },
    )
