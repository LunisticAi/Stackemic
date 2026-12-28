"""Commands and their results."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class CommandSpec:
    """One program with its arguments. No shell reads it."""

    argv: tuple[str, ...]
    working_directory: Path | None = None
    """A relative folder starts at the workspace. The default is the workspace."""
    environment: Mapping[str, str] = field(default_factory=dict)
    """Variables for this command, added to the ones that the policy lets through."""


@dataclass(frozen=True)
class ApprovedCommand:
    """A command that the policy accepted, as it would run."""

    argv: tuple[str, ...]
    working_directory: Path
    inherited_environment: Mapping[str, str]
    """The variables of the application process that the policy lets through."""
    own_environment: Mapping[str, str]
    """The variables given with the command."""

    @property
    def environment(self) -> Mapping[str, str]:
        """The whole environment of the program. An own value wins."""
        return {**self.inherited_environment, **self.own_environment}


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    exit_code: int
    stdout_bytes: bytes
    stderr_bytes: bytes
    stdout_size: int
    """The bytes that the program wrote. It can be more than the kept ones."""
    stderr_size: int

    @property
    def truncated(self) -> bool:
        """Whether a part of an output was not kept."""
        return self.stdout_size > len(self.stdout_bytes) or self.stderr_size > len(
            self.stderr_bytes
        )

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    @property
    def stdout(self) -> str:
        """The output as UTF-8 text with ``\\n`` line ends.

        A byte that is not UTF-8 stays as a surrogate escape, so it is never lost.
        """
        return _text(self.stdout_bytes)

    @property
    def stderr(self) -> str:
        """The error output, decoded as ``stdout``."""
        return _text(self.stderr_bytes)


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="surrogateescape").replace("\r\n", "\n").replace("\r", "\n")


__all__ = ["ApprovedCommand", "CommandResult", "CommandSpec"]
