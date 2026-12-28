"""Values that the Git client returns. Every path is relative to the workspace, with ``/``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class GitChange:
    status: str
    """``A`` added, ``M`` modified, ``D`` deleted, ``T`` type changed, ``R`` renamed, ``C`` copied,
    ``U`` unmerged."""
    path: str
    previous_path: str | None = None
    """The old path of a rename or a copy."""
    added: int | None = None
    """The added lines. ``None`` for a binary file, or when the lines were not asked."""
    deleted: int | None = None


@dataclass(frozen=True)
class GitCommit:
    id: str
    parents: tuple[str, ...]
    author_name: str
    author_email: str
    authored_at: datetime
    subject: str
    body: str
    changes: tuple[GitChange, ...] | None = None
    """The changed files. ``None`` when they were not asked."""


@dataclass(frozen=True)
class GitStatus:
    """One path that differs from the last commit."""

    path: str
    index: str
    """The state in the index: a letter of ``GitChange.status``, ``?`` untracked, or a space."""
    worktree: str
    """The state in the folder, with the same letters."""
    previous_path: str | None = None


@dataclass(frozen=True)
class GitBranch:
    name: str
    commit: str
    remote: bool
    current: bool
    upstream: str | None


@dataclass(frozen=True)
class GitPatch:
    paths: tuple[str, ...]
    """The paths that the patch names."""
    conflicts: tuple[str, ...] = ()
    """The paths that a three-way patch left with conflicts."""


@dataclass(frozen=True)
class GitRemote:
    name: str
    url: str
    push_url: str


@dataclass(frozen=True)
class GitRemoteRef:
    name: str
    """The full name, such as ``refs/heads/main``."""
    commit: str
    """The commit, also for an annotated tag."""


@dataclass(frozen=True)
class GitTag:
    name: str
    commit: str | None
    """``None`` when the tag names an object that is not a commit."""
    created_at: datetime | None
    annotated: bool


@dataclass(frozen=True)
class GitWorktree:
    path: Path
    commit: str | None
    """``None`` in a bare repository or before the first commit."""
    branch: str | None
    """``None`` when no branch is checked out."""
    locked: bool = False
    prunable: bool = False
    main: bool = False
    """The main checkout of the repository."""
    bare: bool = False
    new_branch: bool = False
    """``create_worktree`` made the branch."""


@dataclass(frozen=True)
class GitRepository:
    """Where the repository of a folder is."""

    root: Path
    """The top folder of the checkout."""
    main: Path | None
    """The main checkout. ``None`` when the repository is bare or does not record it."""
    linked: bool
    """Whether ``root`` is a linked worktree."""
    superproject: Path | None
    """The repository that holds this one as a submodule."""


@dataclass(frozen=True)
class GitMerge:
    merged: bool
    """``False`` when the merge stopped on conflicts and waits for you or ``abort_merge``."""
    conflicts: tuple[str, ...] = ()


__all__ = [
    "GitBranch",
    "GitChange",
    "GitCommit",
    "GitMerge",
    "GitPatch",
    "GitRemote",
    "GitRemoteRef",
    "GitRepository",
    "GitStatus",
    "GitTag",
    "GitWorktree",
]
