"""A test run of one package leaves the user cache alone."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def test_the_tests_of_one_plugin_write_nothing_below_home(tmp_path: Path) -> None:
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("STACKEMIC_", "XDG_", "PYTEST_"))
    }
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-cov", "-p", "no:cacheprovider"]
        + ["packages/plugins/idempotency/tests"],
        cwd=REPOSITORY_ROOT,
        env={**kept, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout[-2000:]
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []
