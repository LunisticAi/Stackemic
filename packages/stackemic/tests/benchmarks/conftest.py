from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(
    session: pytest.Session,
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Deselect benchmark assertions unless explicitly enabled.

    Benchmark timings are highly host-dependent and become noisy in shared CI.
    Opt in with STACKEMIC_RUN_BENCHMARKS=1 for dedicated performance runs.
    """

    if os.getenv("STACKEMIC_RUN_BENCHMARKS", "").strip() == "1":
        return

    benchmark_items = []
    active_items = []
    for item in list(items):
        path = str(getattr(item, "fspath", "")).replace("\\", "/")
        if "/tests/benchmarks/" in path:
            benchmark_items.append(item)
        else:
            active_items.append(item)
    if benchmark_items:
        config.hook.pytest_deselected(items=benchmark_items)
        items[:] = active_items
