"""Hand ``setup``, ``update``, and ``uninstall`` off to a fresh ``uvx`` environment.

These commands never replace or remove the tool environment they run from. They re-run
once through ``uvx`` when:

- ``update`` runs: the newest release then upgrades every component to its own release;
- ``setup`` or ``uninstall`` runs from the installed global tool;
- ``setup`` or ``uninstall`` runs in a terminal without the ``setup`` extra (``rich`` and
  ``questionary``). The ``stackemic`` distribution includes that extra, so
  ``uvx stackemic setup`` needs no handoff.

The handoff runs ``uvx --quiet`` so that uv's own output does not come before the interface.
It runs with ``--isolated``: without it, uvx reuses the installed global tool when the
versions match, and that is the environment that these commands replace or remove.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from .components import CLI_DISTRIBUTION
from .probe import Probe
from .release import current_version

HANDOFF_ENV = "STACKEMIC_SETUP_HANDOFF"


def has_rich_ui() -> bool:
    return all(importlib.util.find_spec(name) is not None for name in ("rich", "questionary"))


def _runs_from_tool_environment(probe: Probe) -> bool:
    result = probe.run(["uv", "tool", "dir"], timeout=30)
    if not result.ok or not result.text:
        return False
    tools = Path(result.text).resolve()
    prefix = Path(sys.prefix).resolve()
    return prefix == tools or tools in prefix.parents


def handoff_command(
    probe: Probe,
    *,
    command: str,
    arguments: Sequence[str],
    interactive: bool,
    from_checkout: bool,
) -> list[str] | None:
    """Return the ``uvx`` command to run instead of this process, or ``None``."""
    if os.environ.get(HANDOFF_ENV) or from_checkout or not probe.which("uvx"):
        return None
    if command == "update":
        requirement = f"{CLI_DISTRIBUTION}[setup]@latest"
    elif _runs_from_tool_environment(probe) or (interactive and not has_rich_ui()):
        requirement = f"{CLI_DISTRIBUTION}[setup]=={current_version()}"
    else:
        return None
    return [
        *("uvx", "--quiet", "--isolated", "--from", requirement),
        *("stackemic", command, *arguments),
    ]


def run_handoff(argv: list[str]) -> int:
    """Run the handoff command with the guard set; return its exit code."""
    environment = {**os.environ, HANDOFF_ENV: "1"}
    if os.name != "nt":
        sys.stdout.flush()
        sys.stderr.flush()
        os.execvpe(argv[0], argv, environment)
    return subprocess.run(argv, env=environment, check=False).returncode


__all__ = ["HANDOFF_ENV", "handoff_command", "has_rich_ui", "run_handoff"]
