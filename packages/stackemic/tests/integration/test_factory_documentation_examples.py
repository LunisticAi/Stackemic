"""Replay the canonical Factory application and its refresh verification."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from .test_docs_learning_path import _run_http_stage

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.integration
PAGES = (
    ".docsdoc/templates/user/05-composition/05-factories.mdx",
    "docs/user/05-composition/05-factories.md",
)


def _module(relative, title):
    source = (ROOT / relative).read_text(encoding="utf-8")
    blocks = re.findall(rf'(?ms)^```python title="{re.escape(title)}"\n(.*?)^```$', source)
    assert len(blocks) == 1
    return blocks[0]


@pytest.mark.parametrize("relative", PAGES)
def test_factory_documentation_selector_is_not_a_row_query(tmp_path, relative):
    (tmp_path / "app.py").write_text(_module(relative, "app.py"), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "factory-documentation"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\ndependencies = ["stackemic"]\n',
        encoding="utf-8",
    )
    _run_http_stage(
        tmp_path,
        """
        expected = {'provider': 'catalog', 'external_id': 'item-42'}
        activated = client.post('/workspaces/run', json={})
        assert activated.status_code == 201, activated.text
        assert activated.json() == expected
        missing = client.post('/workspaces/run', json={'external_id': 'missing'})
        assert missing.status_code >= 400, missing.text
        recovered = client.post('/workspaces/run', json={})
        assert recovered.status_code == 201, recovered.text
        assert recovered.json() == expected
        with api.database_runtime.session_local() as session:
            from sqlalchemy import text
            assert session.execute(text('SELECT COUNT(*) FROM workspace_plugins')).scalar_one() == 0
        """,
    )


@pytest.mark.parametrize("relative", PAGES)
def test_factory_documentation_refresh_preserves_valid_revision(tmp_path, relative):
    module = tmp_path / "verify_refresh.py"
    module.write_text(_module(relative, "verify_refresh.py"), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(module)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "packages/stackemic/src")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "Factory refresh verified" in completed.stdout
