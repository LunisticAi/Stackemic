"""Scaling evidence for read-only developer MCP source inspection."""

from __future__ import annotations

import time
from pathlib import Path
from statistics import median

import pytest
from stackemic_mcp.integrations.analyzer import ProjectService


def _write_sources(root: Path, count: int) -> None:
    for index in range(count):
        (root / f"model_{index}.py").write_text(
            (
                "from stackemic import BaseModel, GET, Stack\n\n"
                f"class Model{index}(Stack(BaseModel)):\n"
                "    @GET\n"
                "    def list(self) -> list[object]:\n"
                "        return []\n"
            ),
            encoding="utf-8",
        )


@pytest.mark.benchmark
def test_developer_mcp_project_inspection_scaling(tmp_path: Path) -> None:
    durations: dict[int, float] = {}
    for file_count in (25, 200):
        samples: list[float] = []
        for sample in range(3):
            root = tmp_path / f"{file_count}-{sample}"
            root.mkdir()
            _write_sources(root, file_count)
            service = ProjectService(root)

            started = time.perf_counter()
            result = service.inspect()
            samples.append(time.perf_counter() - started)

            assert result["summary"]["files"] == file_count
            assert result["summary"]["endpoints"] == file_count
        durations[file_count] = median(samples)

    print(
        "developer-mcp inspection: "
        f"25_files={durations[25]:.6f}s "
        f"200_files={durations[200]:.6f}s "
        f"ratio={durations[200] / durations[25]:.3f}"
    )
    assert durations[200] < 10.0
    assert durations[200] / durations[25] < 12.0
