from __future__ import annotations

from pathlib import Path
from urllib.error import URLError

import pytest

from tools import check_action_pins

GOOD = "a" * 40
MISSING = "b" * 40


@pytest.fixture
def workflow_root(tmp_path: Path) -> Path:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(
        f"""jobs:
  validate:
    uses: ./.github/workflows/reusable.yml
  test:
    steps:
      - uses: owner/good@{GOOD} # v1.0.0
      - name: Analyze
        uses: owner/missing/analyze@{MISSING} # v2.0.0
""",
        encoding="utf-8",
    )
    return tmp_path


def test_pins_reads_the_action_repositories(workflow_root: Path) -> None:
    assert check_action_pins.pins(workflow_root) == {
        "owner/good": {GOOD},
        "owner/missing": {MISSING},
    }


def test_a_missing_pin_fails(workflow_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def fetch(repository: str, ref: str) -> int:
        return 200 if ref == GOOD else 422

    assert check_action_pins.main(workflow_root, fetch) == 1
    errors = capsys.readouterr().err
    assert f"Pin does not exist on GitHub: owner/missing@{MISSING}" in errors
    assert GOOD not in errors


def test_existing_pins_pass(workflow_root: Path) -> None:
    assert check_action_pins.main(workflow_root, lambda repository, ref: 200) == 0


def test_a_check_that_cannot_run_fails(
    workflow_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def offline(repository: str, ref: str) -> int:
        raise URLError("offline")

    assert check_action_pins.main(workflow_root, offline) == 1
    assert "Cannot check owner/good" in capsys.readouterr().err
    assert check_action_pins.main(workflow_root, lambda repository, ref: 403) == 1
    assert "GitHub returned 403" in capsys.readouterr().err
    assert check_action_pins.main(tmp_path / "empty", lambda repository, ref: 200) == 1
