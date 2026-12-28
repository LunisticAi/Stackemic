"""Run the application composition examples that readers copy."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
PAGE = ROOT / ".docsdoc/templates/user/05-composition/06-application-composition.mdx"
pytestmark = pytest.mark.integration

_CHECK = """
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    response = client.get("/reports/daily/title")
assert response.status_code == 200, response.text
assert response.json() == {"title": "Daily"}, response.text
"""


def test_a_host_gives_an_orbit_to_its_child_application(tmp_path: Path) -> None:
    section = PAGE.read_text(encoding="utf-8").split("## Orbits and applications\n", 1)[1]
    example = re.search(r"(?ms)^```python\n(.*?)^```$", section)
    assert example is not None
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "composition-doc-example"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    (tmp_path / "app.py").write_text(example.group(1) + _CHECK, encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, "app.py"],
        cwd=tmp_path,
        env={**os.environ, "STACKEMIC_CACHE_DIR": str(tmp_path / "cache")},
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr + completed.stdout
