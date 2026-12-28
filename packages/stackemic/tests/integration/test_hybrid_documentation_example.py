"""The retained hybrid example must commit both records or neither."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from .test_docs_learning_path import _run_http_stage

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "relative",
    (
        ".docsdoc/templates/user/05-composition/03-hybrid-stacks.mdx",
        "docs/user/05-composition/03-hybrid-stacks.md",
    ),
)
def test_hybrid_documentation_commits_and_rolls_back(tmp_path, relative):
    source = (ROOT / relative).read_text(encoding="utf-8")
    blocks = re.findall(r'(?ms)^```python title="app\.py"\n(.*?)^```$', source)
    assert len(blocks) == 1
    (tmp_path / "app.py").write_text(blocks[0], encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "hybrid-documentation"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\ndependencies = ["stackemic"]\n',
        encoding="utf-8",
    )
    _run_http_stage(
        tmp_path,
        """
        assert client.get('/api/enrollments').json() == {'users': 0, 'courses': 0}
        created = client.post('/api/enrollments/enroll', json={
            'user_name': 'Ada', 'course_title': 'Database design',
        })
        assert created.status_code == 201, created.text
        assert created.json()['user']['name'] == 'Ada'
        assert created.json()['course']['title'] == 'Database design'
        assert client.get('/api/enrollments').json() == {'users': 1, 'courses': 1}
        rejected = client.post('/api/enrollments/enroll', json={
            'user_name': 'Grace', 'course_title': 'Database design',
        })
        assert rejected.status_code >= 400, rejected.text
        assert client.get('/api/enrollments').json() == {'users': 1, 'courses': 1}
        """,
    )
