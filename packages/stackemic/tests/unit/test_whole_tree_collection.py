"""One pytest process can collect the tests of every package together."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def _packages_with_a_conftest() -> list[Path]:
    packages = REPOSITORY_ROOT / "packages"
    folders = [*packages.glob("*/tests"), *packages.glob("*/*/tests")]
    return sorted(folder for folder in folders if (folder / "conftest.py").is_file())


def test_packages_with_a_conftest_are_collected_in_one_process(tmp_path: Path) -> None:
    folders = _packages_with_a_conftest()
    assert len(folders) > 1
    files = [str(min(folder.rglob("test_*.py"))) for folder in folders]

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-cov"]
        + ["-p", "no:cacheprovider", *files],
        cwd=REPOSITORY_ROOT,
        env={**os.environ, "STACKEMIC_CACHE_DIR": str(tmp_path / "cache")},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]
