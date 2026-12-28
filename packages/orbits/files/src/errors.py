"""Errors of the Files Orbit."""

from __future__ import annotations

from stackemic.errors import StackemicError


class FilesError(StackemicError):
    """A folder of the workspace cannot be read."""

    status = 409
    code = "files_unreadable"


class FileScopeError(FilesError):
    """The path is outside the workspace or outside the scope."""

    status = 403
    code = "files_scope_refused"


__all__ = ["FileScopeError", "FilesError"]
