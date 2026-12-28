"""The parts of the suite that CI runs on separate machines."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tools.test_parts import files_of_part, parse_part

ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.parametrize("count", [1, 2, 6, 40])
def test_each_file_is_in_exactly_one_part(count: int) -> None:
    files = [
        Path(f"tests/{lane}/test_{n}.py") for lane in ("unit", "integration") for n in range(9)
    ]
    parts = [files_of_part(files, part, count) for part in range(1, count + 1)]

    assert sorted(path for part in parts for path in part) == sorted(files)
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


@pytest.mark.parametrize("value", ["0/6", "7/6", "1", "a/b", "1/0", ""])
def test_a_part_that_would_skip_tests_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="is not a part"):
        parse_part(value)


@pytest.mark.parametrize(
    ("workflow", "job"), [("reusable-validate.yml", "python-tests"), ("warnings.yml", "warnings")]
)
def test_ci_runs_every_part(workflow: str, job: str) -> None:
    text = (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
    settings = yaml.safe_load(text)["jobs"][job]
    parts = settings["strategy"]["matrix"]["part"]

    assert parts == list(range(1, len(parts) + 1))
    assert settings["strategy"]["fail-fast"] is False
    assert settings["env"]["TEST_PART"] == f"${{{{ matrix.part }}}}/{len(parts)}"
    assert '--part "$TEST_PART"' in str(settings["steps"])
