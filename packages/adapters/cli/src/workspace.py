"""Request-local workspace binding for CLI invocations."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

_CLI_WORKSPACE: ContextVar[Path | None] = ContextVar(
    "stackemic_cli_workspace",
    default=None,
)


@contextmanager
def bind_cli_workspace(workspace: Path | str) -> Iterator[Path]:
    resolved = Path(workspace).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError("CLI workspace must be an existing directory.")
    token = _CLI_WORKSPACE.set(resolved)
    try:
        yield resolved
    finally:
        _CLI_WORKSPACE.reset(token)


def current_cli_workspace() -> Path:
    """Return the current invocation workspace, defaulting to local CLI CWD."""

    workspace = _CLI_WORKSPACE.get()
    if workspace is None:
        return Path.cwd().resolve()
    return workspace


__all__ = ["bind_cli_workspace", "current_cli_workspace"]
