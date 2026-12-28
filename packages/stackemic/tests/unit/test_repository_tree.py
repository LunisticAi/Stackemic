"""The repository holds the product, not the work documents of agents."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]
TOOL = ROOT / "tools" / "check_repository_tree.py"


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_repository_tree", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=repository, check=True, capture_output=True)


def _add(repository: Path, name: str) -> None:
    path = repository / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("text\n", encoding="utf-8")
    _git(repository, "add", "--force", name)


def _run(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOL), *arguments], cwd=repository, capture_output=True, text=True
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    return tmp_path


@pytest.mark.parametrize(
    "path",
    [
        "todo.md",
        "CLAUDE.md",
        "packages/stackemic/src/stackemic/runtime/CLAUDE.md",
        "WORKLOG-vectors.md",
        "benchmark-output/result.md",
        "docs/plans/vectors.md",
        "docs/archive/old.md",
        "docs/notes.md",
        "docs/user/vectors-worklog-2026-04-12.md",
        "packages/stackemic/WORKLOG.md",
        "packages/stackemic/plans/vectors.md",
        "packages/stackemic/.claude/settings.json",
        "examples/minimal_app/.stackemic-cache/state.json",
    ],
)
def test_a_work_document_is_refused(path: str) -> None:
    problems = _tool().find_problems([path])
    assert len(problems) == 1
    assert problems[0].startswith(f"{path}: ")


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        ".github/assets/banner.svg",
        "docs/README.md",
        "docs/user/01-start/01-install.md",
        "packages/stackemic/src/stackemic/worklog.py",
        "packages/stackemic/src/stackemic/planning.py",
        ".docsdoc/changes/items/2026-12-26-remove-each-worklog.mdx",
    ],
)
def test_a_product_file_is_accepted(path: str) -> None:
    assert _tool().find_problems([path]) == []


def test_the_tracked_tree_is_clean() -> None:
    result = _run(ROOT)
    assert result.returncode == 0, result.stderr


def test_a_commit_is_refused_only_for_the_files_that_it_adds(repository: Path) -> None:
    _add(repository, "docs/plans/old.md")
    _git(repository, "commit", "--quiet", "-m", "old")
    (repository / "docs/plans/old.md").write_text("changed\n", encoding="utf-8")
    _git(repository, "add", "--all")
    _add(repository, "README.md")
    assert _run(repository, "--staged").returncode == 0
    assert _run(repository).returncode == 1

    _add(repository, "docs/plans/new.md")
    result = _run(repository, "--staged")
    assert result.returncode == 1
    assert "docs/plans/new.md" in result.stderr
    assert "docs/plans/old.md" not in result.stderr


def test_the_check_runs_from_standard_input(repository: Path) -> None:
    """The commit hook of a branch without the tool reads it from another branch."""
    _add(repository, "todo.md")
    result = subprocess.run(
        [sys.executable, "-", "--staged"],
        cwd=repository,
        input=TOOL.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "todo.md" in result.stderr


def test_the_check_runs_before_a_commit_and_in_validation() -> None:
    hooks = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "python tools/check_repository_tree.py --staged" in hooks
    for name in (".github/workflows/reusable-validate.yml", "Makefile"):
        assert "tools/check_repository_tree.py" in (ROOT / name).read_text(encoding="utf-8")
