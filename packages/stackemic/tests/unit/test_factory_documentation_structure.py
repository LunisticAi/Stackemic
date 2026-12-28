"""Factory documentation has one owner, before Orbit integration."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
TEMPLATES = ROOT / ".docsdoc/templates/user"
FACTORY = TEMPLATES / "05-composition/05-factories.mdx"


def test_factory_has_one_public_chapter():
    assert not (TEMPLATES / "05-composition/07-dynamic-stacks.mdx").exists()
    assert not (ROOT / "docs/user/05-composition/07-dynamic-stacks.md").exists()
    assert not (TEMPLATES / "05-composition/08-factories.mdx").exists()
    assert not (ROOT / "docs/user/05-composition/08-factories.md").exists()
    source = FACTORY.read_text(encoding="utf-8")
    assert "# Factories and Artefacts\n" in source
    frontmatter = source.split("---", 2)[1]
    assert re.search(
        r"(?m)^skills:\n  stackemic-dynamic-stacks:\n    description: \S.*$", frontmatter
    )
    assert source.count("skills:") == 1
    assert '<Skill skill="stackemic-dynamic-stacks" part="overview">' in source
    for path in TEMPLATES.rglob("*.mdx"):
        text = path.read_text(encoding="utf-8")
        assert "templates.user.05-composition.07-dynamic-stacks" not in text, path
        assert "05-composition/07-dynamic-stacks.md" not in text, path
        assert "templates.user.05-composition.08-factories" not in text, path
        assert "05-composition/08-factories.md" not in text, path


def test_factory_precedes_orbit_and_application_composition():
    def order(name):
        source = (TEMPLATES / "05-composition" / name).read_text(encoding="utf-8")
        return int(re.search(r"(?m)^  order: (\d+)$", source).group(1))

    assert order("04-constellations.mdx") < order("05-factories.mdx")
    assert (
        order("05-factories.mdx") < order("05-orbits.mdx") < order("06-application-composition.mdx")
    )
    index = (ROOT / "docs/user/00-overview/01-index.md").read_text(encoding="utf-8")
    assert "Use dynamic stacks" not in index


def test_orbit_documentation_does_not_reteach_factory_expansion():
    source = (TEMPLATES / "05-composition/05-orbits.mdx").read_text(encoding="utf-8")
    assert "## Factory expansion products" not in source
    assert "from stackemic.core.factories import expand_factory" not in source
    assert "<templates.user.05-composition.05-factories />" in source
    assert "class ExtensionOrbit(Orbit):" in source
    assert "app.orbit_manifest" in source
