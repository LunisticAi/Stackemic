"""When a Stackemic command may prompt: one rule for people, agents, and automation.

A command prompts only when a person can answer. It does not prompt when ``--yes`` or
``--json`` is given, when stdin or stdout is not a terminal, or when a variable below is
set. Agents often run commands in a pseudo-terminal, where ``isatty()`` is true but nobody
types, so their variables count too. A command that cannot prompt and has no ``--yes``
stops with exit code 2 and :func:`no_input_message`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

NO_INPUT_ENV = "STACKEMIC_NO_INPUT"
AGENT_VARIABLES = ("CLAUDECODE", "CODEX_SANDBOX", "CURSOR_AGENT", "GEMINI_CLI")
NO_INPUT_VARIABLES = ("CI", NO_INPUT_ENV, *AGENT_VARIABLES)
INPUT_ENDED = "Input ended."

_OFF_VALUES = frozenset({"", "0", "false", "no"})


def _is_set(value: str | None) -> bool:
    return value is not None and value.strip().lower() not in _OFF_VALUES


def _is_terminal(stream: object) -> bool:
    try:
        return bool(stream.isatty())  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        return False


def prompt_blocker(
    *,
    yes: bool = False,
    json_output: bool = False,
    environ: Mapping[str, str] | None = None,
    stdin: object | None = None,
    stdout: object | None = None,
) -> str | None:
    """Return why the command must not prompt, or ``None`` when it may prompt."""
    if yes:
        return "--yes"
    if json_output:
        return "--json"
    variables = os.environ if environ is None else environ
    for name in NO_INPUT_VARIABLES:
        if _is_set(variables.get(name)):
            return f"{name} is set"
    if not _is_terminal(sys.stdin if stdin is None else stdin):
        return "stdin is not a terminal"
    if not _is_terminal(sys.stdout if stdout is None else stdout):
        return "stdout is not a terminal"
    return None


def no_input_message(reason: str) -> str:
    return f"Interactive input is unavailable ({reason}). Pass --yes for automation."


__all__ = [
    "AGENT_VARIABLES",
    "INPUT_ENDED",
    "NO_INPUT_ENV",
    "NO_INPUT_VARIABLES",
    "no_input_message",
    "prompt_blocker",
]
