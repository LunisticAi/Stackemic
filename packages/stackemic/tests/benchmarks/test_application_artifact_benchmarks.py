"""Deterministic application artifact identity benchmarks.

Run with ``STACKEMIC_RUN_BENCHMARKS=1``.  Fixtures model both wheel installs
and editable installs without depending on the host environment.
"""

from __future__ import annotations

import os
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from stackemic.packaging.entry_points import (
    APPLICATIONS_ENTRY_POINT_GROUP,
    PLUGINS_ENTRY_POINT_GROUP,
)
from stackemic.runtime.application_service import artifact as artifact_module
from stackemic.runtime.application_service.artifact import artifact_identity
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)

pytestmark = pytest.mark.benchmark


@dataclass(frozen=True)
class _EntryPoint:
    group: str
    name: str
    value: str


class _Distribution:
    def __init__(
        self,
        root: Path,
        name: str,
        files: list[str],
        entry_points: list[_EntryPoint],
        *,
        editable_source: Path | None = None,
    ):
        self._root = root
        self._path = root / f"{name}-1.0.0.dist-info"
        self.files = files
        self.metadata = {"Name": name}
        self.version = "1.0.0"
        self.entry_points = entry_points
        self._editable_source = editable_source

    def locate_file(self, relative: str) -> Path:
        return self._root / relative

    def read_text(self, filename: str) -> str | None:
        if filename != "direct_url.json" or self._editable_source is None:
            return None
        return f'{{"dir_info":{{"editable":true}},"url":"{self._editable_source.as_uri()}"}}'


def _make_distributions(root: Path) -> list[_Distribution]:
    wheel_root = root / "wheel"
    editable_root = root / "editable-install"
    editable_source = root / "editable-source"
    distributions: list[_Distribution] = []

    payload = f"_stackemic_applications/{application_payload_key('wheel-pkg', 'wheel')}"
    wheel_files = [
        f"{payload}/app.py",
        f"{payload}/cli.py",
        f"{payload}/mcp.py",
        *(f"{payload}/module_{index}.py" for index in range(21)),
        "wheel-pkg-1.0.0.dist-info/METADATA",
    ]
    editable_files = [
        "editable-pkg-1.0.0.dist-info/direct_url.json",
    ]
    for base, files in ((wheel_root, wheel_files), (editable_root, editable_files)):
        for index, relative in enumerate(files):
            path = base / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"{relative}\nmodule-index={index}\n".encode("ascii") + b"x" * 65536)
    editable_package = editable_source / "editablepkg"
    editable_package.mkdir(parents=True)
    (editable_package / "__init__.py").write_text("", encoding="utf-8")
    for index in range(24):
        (editable_package / f"module_{index}.py").write_bytes(
            f"MODULE_INDEX = {index}\n".encode("ascii") + b"x" * 65536
        )

    distributions.append(
        _Distribution(
            wheel_root,
            "wheel-pkg",
            wheel_files,
            [
                _EntryPoint(APPLICATIONS_ENTRY_POINT_GROUP, "wheel", APPLICATION_EXPORT_VALUE),
                _EntryPoint(
                    "stackemic.adapter-applications",
                    "9-wheel-pkg.mcp",
                    ADAPTER_APPLICATION_EXPORT_VALUE,
                ),
            ],
        )
    )
    distributions.append(
        _Distribution(
            editable_root,
            "editable-pkg",
            editable_files,
            [
                _EntryPoint(
                    APPLICATIONS_ENTRY_POINT_GROUP,
                    "editable",
                    APPLICATION_EXPORT_VALUE,
                ),
                _EntryPoint(PLUGINS_ENTRY_POINT_GROUP, "plugin", "editablepkg.submodule:plugin"),
            ],
            editable_source=editable_source,
        )
    )
    return distributions


def _samples(call: Any, repetitions: int = 9) -> list[float]:
    values = []
    for _ in range(repetitions):
        start = time.perf_counter()
        call()
        values.append(time.perf_counter() - start)
    return values[1:]


def test_wheel_and_editable_identity_is_deterministic_and_change_aware(tmp_path: Path) -> None:
    distributions = _make_distributions(tmp_path)
    first = artifact_identity(distributions)
    second = artifact_identity(distributions)

    assert first == second
    assert first["digest"]
    assert first["distributions"][0]["name"] == "editable-pkg"
    assert first["distributions"][1]["name"] == "wheel-pkg"

    source = tmp_path / "editable-source/editablepkg/module_23.py"
    before = first["digest"]
    source.write_bytes(source.read_bytes() + b"changed\n")
    os.utime(source, ns=(source.stat().st_atime_ns, source.stat().st_mtime_ns + 1))

    after = artifact_identity(distributions)
    assert after["digest"] != before


def test_repeated_warm_hashing_shows_change_aware_cache_benefit(tmp_path: Path) -> None:
    distributions = _make_distributions(tmp_path)

    def cold_identity() -> dict[str, Any]:
        artifact_module._FILE_DIGEST_CACHE.clear()
        return artifact_identity(distributions)

    cold = _samples(cold_identity)
    artifact_identity(distributions)
    warm = _samples(lambda: artifact_identity(distributions))

    print(
        "artifact_identity "
        f"cold_median={statistics.median(cold):.6f}s "
        f"warm_median={statistics.median(warm):.6f}s"
    )
    assert statistics.median(cold) > 0.0
    assert statistics.median(warm) > 0.0
    assert statistics.median(warm) <= statistics.median(cold) * 0.75
