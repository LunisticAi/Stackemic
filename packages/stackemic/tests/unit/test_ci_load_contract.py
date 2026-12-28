"""The automatic CI load stays small: heavy work runs on a release tag or on demand."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github/workflows"


def _load(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_only_ci_and_secret_scanning_run_on_each_change() -> None:
    automatic = set()
    for path in WORKFLOWS.glob("*.yml"):
        on = _load(path)["on"]
        push_to_branch = "branches" in (on.get("push") or {})
        if "pull_request" in on or push_to_branch:
            automatic.add(path.name)

    assert automatic == {"ci.yml", "secret-scanning.yml"}


def test_ci_is_one_short_linux_job() -> None:
    ci = _load(WORKFLOWS / "ci.yml")

    assert list(ci["jobs"]) == ["check"]
    job = ci["jobs"]["check"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert "strategy" not in job
    assert int(job["timeout-minutes"]) <= 15
    assert ci["concurrency"]["cancel-in-progress"] == "true"


def test_dependabot_opens_grouped_monthly_updates() -> None:
    updates = _load(ROOT / ".github/dependabot.yml")["updates"]

    assert len(updates) == len({update["package-ecosystem"] for update in updates})
    for update in updates:
        assert update["schedule"]["interval"] == "monthly"
        assert any(group["patterns"] == ["*"] for group in update["groups"].values())
