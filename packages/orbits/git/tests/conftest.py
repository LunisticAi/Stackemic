from __future__ import annotations

from pathlib import Path

import pytest

from .repositories import git, write


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with ``inside/a.txt``, ``outside/x.txt``, and one commit."""
    root = (tmp_path / "repo").resolve()
    root.mkdir()
    git(root, "init")
    write(root / "inside" / "a.txt", "a\n")
    write(root / "outside" / "x.txt", "x\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    return root
