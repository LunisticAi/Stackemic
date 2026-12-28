"""Hand a launch to the installation that runs the shared application runtime.

Installations of one app (different environment prefixes) share one runtime home. A
launcher may replace the runtime of another installation only when its version is newer
or that installation was removed; otherwise the client refuses with
``application_runtime_identity_conflict``. A launcher in that case does not fail: it runs
the same launch command with the Stackemic CLI of the running installation, which uses
the running runtime. A source checkout, where the app is installed in editable mode, has a
runtime profile of its own (``paths.runtime_profile``), so it does not share the runtime
of an installed app.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .artifact import execution_identity
from .client import ApplicationRuntimeClient, ApplicationRuntimeError
from .identity import (
    RuntimeIdentityRelation,
    application_runtime_identity,
    compare_runtime_identities,
    installation_prefix,
)
from .keeper import run_bound

# The handoff only reads the runtime home; a runtime that does not answer in this time
# is left to the local launcher, which owns startup and its errors.
_PROBE_TIMEOUT_SECONDS = 2.0
_WINDOWS = os.name == "nt"


@dataclass(frozen=True)
class HandoffTarget:
    """The Stackemic CLI of the installation that runs the shared runtime."""

    cli: Path
    running_prefix: str
    running_version: str
    local_prefix: str


def installation_cli(prefix: Path, *, windows: bool = _WINDOWS) -> Path:
    """Return the path of the Stackemic CLI inside an environment prefix."""

    if windows:
        return prefix / "Scripts" / "stackemic.exe"
    return prefix / "bin" / "stackemic"


def running_installation_handoff(app_name: str) -> HandoffTarget | None:
    """Return the CLI to hand a launch to, or ``None`` to launch from this installation.

    Only a runtime of another installation that this installation may not replace is a
    target, and only while that installation still holds its Stackemic CLI. The running
    installation of this process needs no identity hash, so the common case stays cheap.
    """

    try:
        observer = ApplicationRuntimeClient.for_observation(app_name=app_name)
        ready = observer.probe_readiness(timeout_seconds=_PROBE_TIMEOUT_SECONDS)
    except ApplicationRuntimeError:
        return None
    running = ready.get("runtime_identity") if ready is not None else None
    if not isinstance(running, dict):
        return None
    running_prefix = installation_prefix(running)
    local_prefix = str(execution_identity()["prefix"])
    if not running_prefix or running_prefix == local_prefix:
        return None
    relation = compare_runtime_identities(application_runtime_identity(app_name), running)
    if relation is not RuntimeIdentityRelation.OTHER_INSTALLATION:
        return None
    cli = installation_cli(Path(running_prefix))
    if not cli.is_file():
        return None
    return HandoffTarget(
        cli=cli,
        running_prefix=running_prefix,
        running_version=str(running.get("distribution_version") or ""),
        local_prefix=local_prefix,
    )


def run_handoff(cli: Path, argv: Sequence[str]) -> int:
    """Run ``cli argv`` in place of this launcher and return its exit code.

    On POSIX the CLI replaces this process, so it keeps the process id that the caller
    signals. On Windows it runs in a job object that ends it when this launcher ends.
    """

    command = [str(cli), *argv]
    if _WINDOWS:
        return run_bound(command)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(command[0], command)


__all__ = [
    "HandoffTarget",
    "installation_cli",
    "run_handoff",
    "running_installation_handoff",
]
