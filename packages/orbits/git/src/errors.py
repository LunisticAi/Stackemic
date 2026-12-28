"""Errors of the Git Orbit."""

from __future__ import annotations

from stackemic.errors import StackemicError


class GitError(StackemicError):
    """Git refused or failed the operation. The message is the one that Git wrote."""

    status = 409
    code = "git_failed"


class NotARepositoryError(GitError):
    """The workspace is not in a Git repository."""

    status = 404
    code = "not_a_repository"


class GitArgumentError(GitError):
    """A revision or a branch name is not valid, or Git could read it as an option."""

    status = 422
    code = "git_argument_invalid"


class GitScopeError(GitError):
    """The operation touches a path outside the workspace or outside the scope."""

    status = 403
    code = "git_scope_refused"


class GitTimeoutError(GitError):
    """Git ran longer than its timeout. It was stopped."""

    status = 504
    code = "git_timeout"


class GitOutputLimitError(GitError):
    """Git wrote more than its output limit. It was stopped."""

    status = 500
    code = "git_output_limit"


class GitUnavailableError(GitError):
    """The ``git`` program does not exist or cannot start."""

    status = 503
    code = "git_unavailable"


__all__ = [
    "GitArgumentError",
    "GitError",
    "GitOutputLimitError",
    "GitScopeError",
    "GitTimeoutError",
    "GitUnavailableError",
    "NotARepositoryError",
]
