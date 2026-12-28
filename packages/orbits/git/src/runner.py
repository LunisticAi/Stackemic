"""Run the ``git`` program through the commands of the application."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from stackemic.orbits.commands import (
    CommandNotFoundError,
    CommandOutputLimitError,
    CommandResult,
    CommandTimeoutError,
    SyncCommandClient,
)

from .errors import (
    GitError,
    GitOutputLimitError,
    GitTimeoutError,
    GitUnavailableError,
    NotARepositoryError,
)

# These variables point Git at another repository, index, or object store. Without them, each
# command works in the repository of its folder.
_OTHER_REPOSITORY = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_WORK_TREE",
    }
)
# What Git and the programs that it starts need to find keys, configuration, and proxies.
_GIT_NEEDS = frozenset(
    {
        "ALL_PROXY",
        "DBUS_SESSION_BUS_ADDRESS",
        "GNUPGHOME",
        "GPG_AGENT_INFO",
        "GPG_TTY",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "SSH_AGENT_PID",
        "SSH_ASKPASS",
        "SSH_AUTH_SOCK",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "XDG_CONFIG_HOME",
        "XDG_RUNTIME_DIR",
    }
)


def git_environment() -> dict[str, str]:
    """The variables of the application process that Git receives besides the policy's own."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if name.upper() in _GIT_NEEDS or (name.startswith("GIT_") and name not in _OTHER_REPOSITORY)
    }
    # The runner reads one message of Git, so Git must write it in English.
    return {**kept, "GIT_TERMINAL_PROMPT": "0", "LANGUAGE": "en"}


def git_message(result: CommandResult) -> str:
    """The text that Git wrote about a failure."""
    text = result.stderr.strip() or result.stdout.strip()
    return text or f"git ended with exit code {result.exit_code}"


class GitRunner:
    """Runs Git in one folder and turns a failure into a ``GitError``."""

    def __init__(self, commands: SyncCommandClient) -> None:
        self.commands = commands

    @property
    def folder(self) -> Path:
        return self.commands.workspace.path

    def run(self, *arguments: str, input: bytes | None = None, check: bool = True) -> CommandResult:
        try:
            result = self.commands.run(
                # Without it, a check in a subfolder does not see the files outside.
                ["git", "-c", "diff.relative=false", *arguments],
                environment=git_environment(),
                input=input,
                # The client builds these arguments. A path such as tools/sh is not a shell.
                check_arguments=False,
            )
        except CommandNotFoundError as exc:
            raise GitUnavailableError(str(exc)) from exc
        except CommandTimeoutError as exc:
            raise GitTimeoutError(str(exc)) from exc
        except CommandOutputLimitError as exc:
            raise GitOutputLimitError(str(exc)) from exc
        if check and not result.ok:
            message = git_message(result)
            if "not a git repository" in message.lower():
                raise NotARepositoryError("The workspace is not in a Git repository")
            raise GitError(message)
        return result

    def lines(self, *arguments: str) -> list[str]:
        """The fields of an output that ends each one with a NUL byte."""
        return split_nul(self.run(*arguments).stdout_bytes)

    def nul(self, arguments: Sequence[str], data: Sequence[str]) -> CommandResult:
        """Run with ``data`` as NUL-ended fields on the standard input."""
        encoded = b"".join(os.fsencode(item) + b"\x00" for item in data)
        return self.run(*arguments, input=encoded, check=False)


def split_lines(text: str) -> list[str]:
    """The lines of an output. ``str.splitlines`` also splits at characters that a name can hold."""
    return text.removesuffix("\n").split("\n") if text else []


def split_nul(output: bytes) -> list[str]:
    text = output.decode("utf-8", errors="surrogateescape")
    return text.split("\x00")[:-1] if text.endswith("\x00") else [part for part in [text] if part]


__all__ = ["GitRunner", "git_environment", "git_message", "split_lines", "split_nul"]
