"""The part of the runtime identity that names the installation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from stackemic.runtime.application_service.artifact import execution_identity


def test_the_windowless_interpreter_is_the_same_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows service runs with pythonw.exe, and the commands run with python.exe."""

    console = tmp_path / "python.exe"
    windowless = tmp_path / "pythonw.exe"
    console.touch()
    windowless.touch()

    monkeypatch.setattr(sys, "executable", str(console))
    command = execution_identity()
    monkeypatch.setattr(sys, "executable", str(windowless))

    assert execution_identity() == command


def test_a_windowless_interpreter_without_a_console_one_keeps_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    windowless = tmp_path / "pythonw.exe"
    windowless.touch()
    monkeypatch.setattr(sys, "executable", str(windowless))

    assert execution_identity()["interpreter"] == str(windowless.resolve())


@pytest.mark.skipif(sys.platform != "win32", reason="runs both Windows interpreters")
def test_both_windows_interpreters_report_one_installation(tmp_path: Path) -> None:
    script = (
        "import json, pathlib, sys;"
        "from stackemic.runtime.application_service.artifact import execution_identity;"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps(execution_identity()))"
    )
    reports = []
    for name in ("python.exe", "pythonw.exe"):
        report = tmp_path / f"{name}.json"
        interpreter = Path(sys.executable).with_name(name)
        subprocess.run([interpreter, "-c", script, report], check=True, timeout=60)
        reports.append(json.loads(report.read_text()))

    assert reports[0] == reports[1]
