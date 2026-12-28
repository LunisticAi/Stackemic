from __future__ import annotations

from pathlib import Path
from typing import Literal

TestLane = Literal["unit", "integration", "e2e", "benchmark"]


def lane_for_test_path(path: str | Path) -> TestLane:
    parts = {part.lower() for part in Path(path).parts}
    if "benchmarks" in parts:
        return "benchmark"
    if "e2e" in parts:
        return "e2e"
    if "integration" in parts:
        return "integration"
    return "unit"


__all__ = ["TestLane", "lane_for_test_path"]
