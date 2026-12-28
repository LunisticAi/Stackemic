"""Public documentation uses subject pages, not intermediate chooser pages."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _checker():
    spec = importlib.util.spec_from_file_location(
        "chooser_topology", ROOT / "tools/check_docs_topology.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "title", ("Choose a composition surface", "Select an adapter", "Pick a plugin")
)
@pytest.mark.parametrize("location", ("title", "heading"))
def test_user_categories_reject_chooser_page(tmp_path, monkeypatch, title, location):
    checker = _checker()
    relative = ".docsdoc/templates/user/04-basics/01-models-and-fields.mdx"
    monkeypatch.setattr(checker, "SOURCE_FAMILIES", {"core": (relative,)})
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\npaths:\n- ./packages/example\nuser_facing:\n"
        "  section: basics\n  section_order: 4\n"
        f"  title: {title if location == 'title' else 'Models and Fields'}\n"
        f"---\n\n# {title if location == 'heading' else 'Models and Fields'}\n",
        encoding="utf-8",
    )
    assert any("chooser page" in error for error in checker.check_user_categories(tmp_path))


def test_subject_page_can_explain_configuration_choices(tmp_path, monkeypatch):
    checker = _checker()
    relative = ".docsdoc/templates/user/04-basics/01-models-and-fields.mdx"
    monkeypatch.setattr(checker, "SOURCE_FAMILIES", {"core": (relative,)})
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\npaths:\n- ./packages/example\nuser_facing:\n"
        "  section: basics\n  section_order: 4\n  title: Models and Fields\n"
        "---\n\n# Models and Fields\n\n## Choose a column type\n\nUse the type your data needs.\n",
        encoding="utf-8",
    )
    assert checker.check_user_categories(tmp_path) == []


def test_retired_composition_chooser_has_no_live_source_or_route():
    assert not (ROOT / ".docsdoc/templates/user/05-composition/01-composition.mdx").exists()
    assert not (ROOT / "docs/user/05-composition/01-composition.md").exists()
    for path in (ROOT / ".docsdoc/templates/user").rglob("*.mdx"):
        text = path.read_text(encoding="utf-8")
        assert "templates.user.05-composition.01-composition" not in text, path
        assert "05-composition/01-composition.md" not in text, path
    checker = _checker()
    assert checker.SKILL_OWNER_TEMPLATES["stackemic-composition"].endswith("03-hybrid-stacks.mdx")
    assert checker.check_user_categories(ROOT) == []
