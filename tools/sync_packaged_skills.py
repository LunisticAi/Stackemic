"""Copy the dispatched Stackemic skills into the stackemic-core package.

``stackemic setup`` installs agent skills from the package, so the wheel must carry them.
Docsdoc writes the skills to ``.agents/skills`` (and identical copies for other agents); this
script mirrors that folder into ``packages/stackemic/src/stackemic/tooling/skills``. Run it
after ``docsdoc dispatch``; ``test_packaged_skills_match_the_dispatched_skills`` fails until
the copies match.

The package carries the skills but not the repository docs. A relative link from a skill to a
repository file becomes a link to that file on GitHub at the release tag, so the link shows the
docs of the installed version. Links between the skills stay relative.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / ".agents" / "skills"
TARGET = ROOT / "packages" / "stackemic" / "src" / "stackemic" / "tooling" / "skills"
REPOSITORY_URL = "https://github.com/Lunisticai/Stackemic"
LINK = re.compile(r"\]\(([^)\s]+)\)")


def version() -> str:
    """The release version of the repository, without the ``v`` of the tag."""
    return (ROOT / "version.txt").read_text(encoding="utf-8").strip()


def _packaged_target(target: str) -> str:
    split = urlsplit(target)
    if split.scheme or split.netloc or not split.path or split.path.startswith("/"):
        return target
    # Resolve from the dispatched location of every skill: .agents/skills/<skill>/SKILL.md.
    resolved = (SOURCE / "skill" / split.path).resolve()
    if resolved.is_relative_to(SOURCE.resolve()) or not resolved.is_relative_to(ROOT):
        return target
    path = resolved.relative_to(ROOT).as_posix()
    anchor = f"#{split.fragment}" if split.fragment else ""
    return f"{REPOSITORY_URL}/blob/v{version()}/{path}{anchor}"


def packaged_text(text: str) -> str:
    """The text of a packaged SKILL.md: its repository links point to the release tag."""
    return LINK.sub(lambda match: f"]({_packaged_target(match.group(1))})", text)


def main() -> int:
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True)
    for skill in sorted(path for path in SOURCE.iterdir() if (path / "SKILL.md").is_file()):
        shutil.copytree(skill, TARGET / skill.name)
        packaged = TARGET / skill.name / "SKILL.md"
        packaged.write_text(packaged_text(packaged.read_text(encoding="utf-8")), encoding="utf-8")
    (TARGET / "README.md").write_text(
        "# Packaged agent skills\n\n"
        "Copies of `.agents/skills`, made by `tools/sync_packaged_skills.py`. Their links to\n"
        "repository files point to GitHub at the release tag. Do not edit:\n"
        "change the Docsdoc skill templates, dispatch, then run the script.\n"
        "`stackemic setup` copies these skills into the selected coding agents.\n",
        encoding="utf-8",
    )
    print(f"Copied {len(list(TARGET.glob('*/SKILL.md')))} skills to {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
