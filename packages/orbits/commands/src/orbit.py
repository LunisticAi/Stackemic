"""The commands Orbit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stackemic.orbits import WorkspaceOrbit, WorkspaceSource

from .client import DEFAULT_OUTPUT_LIMIT, DEFAULT_TIMEOUT, CommandClient, check_limits
from .policy import CommandPolicy


class Commands(WorkspaceOrbit):
    """Gives endpoints ``self.ctx.orbits.commands``.

    It publishes no endpoint: an endpoint that runs a command is code that you write.
    """

    client_type = CommandClient

    def __init__(
        self,
        workspace: WorkspaceSource | None = None,
        *,
        policy: CommandPolicy | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        output_limit: int = DEFAULT_OUTPUT_LIMIT,
    ) -> None:
        check_limits(timeout, output_limit)
        object.__setattr__(self, "policy", policy or CommandPolicy())
        object.__setattr__(self, "timeout", timeout)
        object.__setattr__(self, "output_limit", output_limit)
        super().__init__("commands", workspace=workspace)

    policy: CommandPolicy
    timeout: float
    output_limit: int

    def client(self, root: Path, app: Any = None) -> CommandClient:
        return CommandClient(
            root, policy=self.policy, timeout=self.timeout, output_limit=self.output_limit
        )

    @staticmethod
    def for_application(app: Any, root: Path) -> CommandClient:
        """Return the client that another Orbit uses to run its programs in ``root``.

        It has the policy and the limits of the ``Commands`` Orbit of the application, or the
        defaults when the application has none.
        """
        for orbit in getattr(app, "orbits", {}).values():
            if isinstance(orbit, Commands):
                return orbit.client(root, app)
        return CommandClient(root)


__all__ = ["Commands"]
