from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    if os.getenv("STACKEMIC_RUN_BENCHMARKS", "").strip() == "1":
        return

    benchmark_items = [
        item
        for item in items
        if "/tests/benchmarks/" in str(getattr(item, "fspath", "")).replace("\\", "/")
    ]
    if benchmark_items:
        config.hook.pytest_deselected(items=benchmark_items)
        items[:] = [item for item in items if item not in benchmark_items]
