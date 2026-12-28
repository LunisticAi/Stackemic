"""Commit ownership policy of a managed operation."""

from __future__ import annotations

from enum import Enum


class CommitPolicy(Enum):
    """Who commits for the root of one managed operation."""

    COMMIT_ON_SUCCESS = "commit_on_success"
    EXPLICIT_ONLY = "explicit_only"
    RUNTIME_ONLY = "runtime_only"


COMMITTING_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE", "WEBSOCKET"})
