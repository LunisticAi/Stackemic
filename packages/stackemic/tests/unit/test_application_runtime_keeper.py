"""The crash-restart keeper that runs the supervised runtime under Task Scheduler."""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

import pytest
from stackemic.runtime.application_service import keeper
from stackemic.runtime.application_service.keeper import RESTART_DELAY_SECONDS, crashed, keep

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")


@pytest.mark.parametrize(
    ("returncode", "expected"),
    [
        (0, False),
        (1, False),
        (3, False),
        (-signal.SIGSEGV, True),
        (-signal.SIGABRT, True),
        (-signal.SIGKILL, True),
        (-signal.SIGTERM, False),
        (-signal.SIGINT, False),
        (-1, False),  # SIGHUP
        (-13, False),  # SIGPIPE
        (0xC0000005, True),  # STATUS_ACCESS_VIOLATION
        (0xC00000FD, True),  # STATUS_STACK_OVERFLOW
        (0xC0000409, True),  # STATUS_STACK_BUFFER_OVERRUN
        (0xC000013A, False),  # STATUS_CONTROL_C_EXIT
    ],
)
def test_crashed_matches_systemd_on_abnormal(returncode: int, expected: bool) -> None:
    assert crashed(returncode) is expected


def test_keep_restarts_after_each_crash_then_returns_the_clean_exit_code() -> None:
    outcomes = iter([-signal.SIGSEGV, 0xC0000005, 0])
    runs: list[list[str]] = []
    sleeps: list[float] = []

    def spawn(argv: list[str]) -> int:
        runs.append(list(argv))
        return next(outcomes)

    assert keep(["python", "-m", "service"], spawn=spawn, sleep=sleeps.append) == 0
    assert runs == [["python", "-m", "service"]] * 3
    assert sleeps == [RESTART_DELAY_SECONDS, RESTART_DELAY_SECONDS]
    assert RESTART_DELAY_SECONDS == 10.0


def test_keep_does_not_restart_an_ordinary_failure() -> None:
    sleeps: list[float] = []

    assert keep(["service"], spawn=lambda _argv: 2, sleep=sleeps.append) == 2
    assert sleeps == []


@posix_only
def test_keep_restarts_a_real_process_that_crashed(tmp_path: Path) -> None:
    marker = tmp_path / "runs"
    script = (
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        f"marker = Path({str(marker)!r})\n"
        "runs = int(marker.read_text()) if marker.exists() else 0\n"
        "marker.write_text(str(runs + 1))\n"
        "if runs == 0:\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
        "sys.exit(0)\n"
    )

    assert keep([sys.executable, "-c", script], sleep=lambda _delay: None) == 0
    assert marker.read_text() == "2"


def test_main_runs_the_command_after_the_separator(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_keep(argv: list[str]) -> int:
        seen.append(list(argv))
        return 0

    monkeypatch.setattr(keeper, "keep", fake_keep)

    assert keeper.main(["--", "pythonw.exe", "-I", "-m", "service"]) == 0
    assert seen == [["pythonw.exe", "-I", "-m", "service"]]


@pytest.mark.parametrize("argv", [[], ["--"], ["pythonw.exe"]])
def test_main_rejects_a_missing_command(argv: list[str]) -> None:
    assert keeper.main(argv) == 2
