"""Clients that run commands in one workspace."""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path

from stackemic.orbits import OrbitClient, WorkspaceRoot, threaded

from .errors import CommandFailedError
from .policy import CommandPolicy
from .runner import run_process
from .types import ApprovedCommand, CommandResult, CommandSpec

DEFAULT_TIMEOUT = 30.0
DEFAULT_OUTPUT_LIMIT = 32 * 1024 * 1024


def check_limits(timeout: float, output_limit: int) -> None:
    """Raise ``ValueError`` for a limit of zero or less."""
    for name, value in (("timeout", timeout), ("output_limit", output_limit)):
        if value <= 0:
            raise ValueError(f"Commands {name} must be greater than zero.")


class SyncCommandClient:
    """Runs programs in one workspace. ``CommandClient`` is its async form."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        policy: CommandPolicy | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        output_limit: int = DEFAULT_OUTPUT_LIMIT,
    ) -> None:
        check_limits(timeout, output_limit)
        self.workspace = WorkspaceRoot(Path(workspace))
        self.policy = policy or CommandPolicy()
        self.timeout = timeout
        self.output_limit = output_limit

    def with_limits(
        self, *, timeout: float | None = None, output_limit: int | None = None
    ) -> SyncCommandClient:
        """Return a client with other limits. A limit that is not given stays."""
        return SyncCommandClient(
            self.workspace.path,
            policy=self.policy,
            timeout=self.timeout if timeout is None else timeout,
            output_limit=self.output_limit if output_limit is None else output_limit,
        )

    def approve(
        self,
        argv: Sequence[str],
        *,
        working_directory: str | Path | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> ApprovedCommand:
        """Return the command as it would run, with its folder and its whole environment.

        Raises ``CommandPolicyError`` when the policy refuses it. Nothing starts.
        """
        return self.policy.approve(_spec(argv, working_directory, environment), self.workspace)

    def run(
        self,
        argv: Sequence[str],
        *,
        working_directory: str | Path | None = None,
        environment: Mapping[str, str] | None = None,
        input: bytes | str | None = None,
        timeout: float | None = None,
        output_limit: int | None = None,
        truncate: bool = False,
        check: bool = False,
        check_arguments: bool = True,
    ) -> CommandResult:
        """Run a program and wait for its end.

        Args:
            argv: The program and its arguments. No shell reads them.
            working_directory: A folder in the workspace. The default is the workspace.
            environment: Variables for this command.
            input: The standard input. Without it, the program reads an empty input.
            timeout: Seconds before the command and its child processes are stopped.
            output_limit: The largest size in bytes of the standard output and of the error
                output. Each has its own limit.
            truncate: Keep the first ``output_limit`` bytes of each output and let the program
                go on. Without it, a larger output stops the program.
            check: Raise ``CommandFailedError`` when the exit code is not zero.
            check_arguments: Search the arguments for shells and inline code. Pass ``False``
                only when your code, and not a caller, built every argument.
        """
        approved = self.policy.approve(
            _spec(argv, working_directory, environment),
            self.workspace,
            check_arguments=check_arguments,
        )
        result = run_process(
            approved.argv,
            working_directory=str(approved.working_directory),
            environment=approved.environment,
            data=input.encode() if isinstance(input, str) else input,
            timeout=self.timeout if timeout is None else timeout,
            output_limit=self.output_limit if output_limit is None else output_limit,
            truncate=truncate,
        )
        if check and not result.ok:
            detail = (result.stderr.strip() or result.stdout.strip()).splitlines()
            raise CommandFailedError(
                f"{approved.argv[0]} ended with exit code {result.exit_code}"
                + (f": {detail[-1]}" if detail else ""),
                result=result,
            )
        return result

    def shell_text(self, argv: Sequence[str]) -> str:
        """Return ``argv`` as one quoted line for a person to read or paste in a shell."""
        return shlex.join(argv)


class CommandClient(OrbitClient[SyncCommandClient]):
    """Runs programs in one workspace. ``sync`` is the same client for synchronous code."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        policy: CommandPolicy | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        output_limit: int = DEFAULT_OUTPUT_LIMIT,
    ) -> None:
        super().__init__(
            SyncCommandClient(workspace, policy=policy, timeout=timeout, output_limit=output_limit)
        )

    def with_limits(
        self, *, timeout: float | None = None, output_limit: int | None = None
    ) -> CommandClient:
        """Return a client with other limits. A limit that is not given stays."""
        return type(self)._wrapping(
            self.sync.with_limits(timeout=timeout, output_limit=output_limit)
        )

    approve = threaded(SyncCommandClient.approve)
    run = threaded(SyncCommandClient.run)

    def shell_text(self, argv: Sequence[str]) -> str:
        """Return ``argv`` as one quoted line for a person to read or paste in a shell."""
        return self.sync.shell_text(argv)


def _spec(
    argv: Sequence[str],
    working_directory: str | Path | None,
    environment: Mapping[str, str] | None,
) -> CommandSpec:
    if isinstance(argv, str):
        raise TypeError("argv is a list of the program and its arguments, not one string")
    return CommandSpec(
        argv=tuple(argv),
        working_directory=None if working_directory is None else Path(working_directory),
        environment=dict(environment or {}),
    )


__all__ = ["CommandClient", "SyncCommandClient"]
