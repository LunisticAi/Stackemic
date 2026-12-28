"""Git repositories, worktrees, and commits in the workspace of an application."""

from .attribution import CommitAttribution
from .client import GitClient, SyncGitClient
from .errors import (
    GitArgumentError,
    GitError,
    GitOutputLimitError,
    GitScopeError,
    GitTimeoutError,
    GitUnavailableError,
    NotARepositoryError,
)
from .orbit import Git
from .types import (
    GitBranch,
    GitChange,
    GitCommit,
    GitMerge,
    GitPatch,
    GitRemote,
    GitRemoteRef,
    GitRepository,
    GitStatus,
    GitTag,
    GitWorktree,
)

__all__ = [
    "CommitAttribution",
    "Git",
    "GitArgumentError",
    "GitBranch",
    "GitChange",
    "GitClient",
    "GitCommit",
    "GitError",
    "GitMerge",
    "GitOutputLimitError",
    "GitPatch",
    "GitRemote",
    "GitRemoteRef",
    "GitRepository",
    "GitScopeError",
    "GitStatus",
    "GitTag",
    "GitTimeoutError",
    "GitUnavailableError",
    "GitWorktree",
    "NotARepositoryError",
    "SyncGitClient",
]
