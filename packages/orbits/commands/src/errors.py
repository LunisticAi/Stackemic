"""Errors of the commands Orbit."""

from __future__ import annotations

from stackemic.errors import StackemicError

from .types import CommandResult


class CommandError(StackemicError):
    """Base of every command error."""

    status = 500
    code = "command_error"


class CommandPolicyError(CommandError):
    """The policy refused the command. It did not start."""

    status = 403
    code = "command_refused"


class CommandPolicyWarning(UserWarning):
    """The command runs a shell or inline code, which the policy cannot check."""


class CommandNotFoundError(CommandError):
    """The program does not exist or cannot start."""

    status = 503
    code = "command_not_found"


class _CommandResultError(CommandError):
    """An error that holds the output of the command in ``result``."""

    def __init__(self, message: str, *, result: CommandResult) -> None:
        super().__init__(message)
        self.result = result


class CommandTimeoutError(_CommandResultError):
    """The command ran longer than its timeout. It was stopped with its child processes."""

    status = 504
    code = "command_timeout"


class CommandOutputLimitError(_CommandResultError):
    """The command wrote more than its output limit. It was stopped."""

    code = "command_output_limit"


class CommandFailedError(_CommandResultError):
    """The command ended with an exit code other than zero. ``result`` holds its output."""

    code = "command_failed"


__all__ = [
    "CommandError",
    "CommandFailedError",
    "CommandNotFoundError",
    "CommandOutputLimitError",
    "CommandPolicyError",
    "CommandPolicyWarning",
    "CommandTimeoutError",
]
