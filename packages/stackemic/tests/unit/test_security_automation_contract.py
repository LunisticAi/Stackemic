from __future__ import annotations

from pathlib import Path


def test_security_automation_workflows_exist() -> None:
    root = Path(__file__).resolve().parents[4]

    for path in [
        root / ".github/dependabot.yml",
        root / ".github/workflows/codeql.yml",
        root / ".github/workflows/scorecards.yml",
    ]:
        assert path.exists()

    dependabot = path = (root / ".github/dependabot.yml").read_text(encoding="utf-8")
    codeql = (root / ".github/workflows/codeql.yml").read_text(encoding="utf-8")
    scorecards = (root / ".github/workflows/scorecards.yml").read_text(encoding="utf-8")

    assert "github-actions" in dependabot
    assert "package-ecosystem: pip" in dependabot
    assert "uses: github/codeql-action/analyze@" in codeql
    assert "ossf/scorecard-action" in scorecards
