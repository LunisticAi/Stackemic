from __future__ import annotations

import statistics
import time
from pathlib import Path

import pytest
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult

pytestmark = pytest.mark.benchmark


class _MeasuredResolver:
    def __init__(self) -> None:
        self.calls = 0

    def resolve(self) -> MetadataResolveResult:
        self.calls += 1
        time.sleep(0.02)
        return MetadataResolveResult(
            status="unavailable",
            diagnostics=(),
            metadata=None,
            provenance="none",
        )


def test_repeated_editor_analysis_does_not_repeat_metadata_resolution(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "models.py"
    source = (
        "from stackemic import BaseModel, GET, Stack\n\n"
        "class User(Stack(BaseModel)):\n"
        "    @GET()\n"
        "    def list(self):\n"
        "        return []\n"
    )
    resolver = _MeasuredResolver()
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=resolver)

    start = time.perf_counter()
    analyzer.analyze_source(source_path, source)
    cold_seconds = time.perf_counter() - start

    warm_samples: list[float] = []
    for index in range(50):
        start = time.perf_counter()
        analyzer.analyze_source(source_path, f"{source}\n# edit {index}\n")
        warm_samples.append(time.perf_counter() - start)

    warm_median_seconds = statistics.median(warm_samples)
    print(
        f"cold={cold_seconds:.6f}s warm_median={warm_median_seconds:.6f}s "
        f"metadata_resolutions={resolver.calls}"
    )

    assert resolver.calls == 1
    assert warm_median_seconds < cold_seconds / 5
