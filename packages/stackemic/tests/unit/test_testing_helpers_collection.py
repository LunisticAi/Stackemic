from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_imported_testing_helpers_are_not_collected_with_default_pytest_naming(
    tmp_path: Path,
) -> None:
    (tmp_path / "test_consumer.py").write_text(
        "from stackemic.tooling.testing.helpers import testing_database_for\n\n\n"
        "def test_real() -> None:\n"
        "    assert callable(testing_database_for)\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    collected = [line for line in completed.stdout.splitlines() if "::" in line]
    assert collected == ["test_consumer.py::test_real"]
