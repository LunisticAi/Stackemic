"""The rule that decides when Stackemic commands may prompt."""

from __future__ import annotations

import io

import pytest
from stackemic.tooling.terminal import (
    NO_INPUT_VARIABLES,
    no_input_message,
    prompt_blocker,
)


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Closed(io.StringIO):
    def isatty(self) -> bool:
        raise ValueError("I/O operation on closed file")


def _blocker(environ: dict[str, str] | None = None, **flags: bool) -> str | None:
    return prompt_blocker(environ=environ or {}, stdin=_Tty(), stdout=_Tty(), **flags)


def test_terminal_without_markers_can_prompt() -> None:
    assert _blocker() is None


@pytest.mark.parametrize(("flag", "reason"), [("yes", "--yes"), ("json_output", "--json")])
def test_flags_turn_prompts_off(flag: str, reason: str) -> None:
    assert _blocker(**{flag: True}) == reason


def test_known_variables_are_listed() -> None:
    assert {"CI", "STACKEMIC_NO_INPUT", "CLAUDECODE"} <= set(NO_INPUT_VARIABLES)


@pytest.mark.parametrize("name", NO_INPUT_VARIABLES)
@pytest.mark.parametrize("value", ["1", "true", "yes", "seatbelt"])
def test_variables_turn_prompts_off(name: str, value: str) -> None:
    assert _blocker({name: value}) == f"{name} is set"


@pytest.mark.parametrize("value", ["", "0", "false", "False", "no", " "])
def test_off_values_do_not_count(value: str) -> None:
    assert _blocker({"CI": value, "STACKEMIC_NO_INPUT": value}) is None


@pytest.mark.parametrize(
    ("stdin", "stdout", "reason"),
    [
        (io.StringIO(), _Tty(), "stdin is not a terminal"),
        (_Tty(), io.StringIO(), "stdout is not a terminal"),
        (object(), _Tty(), "stdin is not a terminal"),
        (_Closed(), _Tty(), "stdin is not a terminal"),
    ],
)
def test_streams_that_are_not_terminals_turn_prompts_off(
    stdin: object, stdout: object, reason: str
) -> None:
    assert prompt_blocker(environ={}, stdin=stdin, stdout=stdout) == reason


def test_message_names_the_reason_and_the_flag() -> None:
    message = no_input_message("CLAUDECODE is set")
    assert "CLAUDECODE is set" in message
    assert "--yes" in message
