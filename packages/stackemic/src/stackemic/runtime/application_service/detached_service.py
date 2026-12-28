"""Detach the persistent application runtime from its short-lived caller."""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath

DETACH_SIGNAL_ENVIRONMENT_KEY = "STACKEMIC_RUNTIME_DETACH_SIGNAL_FD"

_WINDOWS_BOOTSTRAP = """\
import json, os, sys
from pathlib import Path
p = Path(sys.argv[1])
d = json.loads(p.read_text(encoding="utf-8"))
p.unlink()
os.environ.clear()
os.environ.update(d["environment"])
os.chdir(d["cwd"])
sys.path[:] = d["sys_path"]
log = open(d["log_path"], "a", encoding="utf-8", buffering=1)
sys.stdout = log
sys.stderr = log
from stackemic.runtime.application_service.service import main
raise SystemExit(main(d["argv"]))
"""

_WINDOWS_WMI_BROKER = """\
$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = $env:STACKEMIC_DETACHED_COMMAND
    CurrentDirectory = $env:STACKEMIC_DETACHED_CWD
}
if ($result.ReturnValue -ne 0) { exit $result.ReturnValue }
"""


def _service_argv(app_name: str, startup_attempt_id: str) -> list[str]:
    return ["--app", app_name, "--startup-attempt", startup_attempt_id]


def _windows_powershell() -> str:
    """The full path: a caller such as an agent can pass a ``PATH`` without the system folders."""
    root = PureWindowsPath(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    return str(root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _spawn_windows(app_name: str, startup_attempt_id: str) -> None:
    cwd = Path.cwd()
    descriptor = cwd / f".detached-runtime-{startup_attempt_id}.json"
    descriptor.write_text(
        json.dumps(
            {
                "argv": _service_argv(app_name, startup_attempt_id),
                "cwd": str(cwd),
                "environment": dict(os.environ),
                "log_path": str(cwd / "service.log"),
                "sys_path": list(sys.path),
            }
        ),
        encoding="utf-8",
    )
    descriptor.chmod(0o600)
    command = subprocess.list2cmdline([sys.executable, "-c", _WINDOWS_BOOTSTRAP, str(descriptor)])
    broker_environment = os.environ.copy()
    broker_environment["STACKEMIC_DETACHED_COMMAND"] = command
    broker_environment["STACKEMIC_DETACHED_CWD"] = str(cwd)
    encoded_broker = base64.b64encode(_WINDOWS_WMI_BROKER.encode("utf-16-le")).decode("ascii")
    completed = subprocess.run(
        [
            _windows_powershell(),
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-EncodedCommand",
            encoded_broker,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=broker_environment,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW"),
        check=False,
    )
    if completed.returncode != 0:
        descriptor.unlink(missing_ok=True)
        raise RuntimeError(f"Windows runtime broker failed with exit code {completed.returncode}.")


def _spawn_posix(app_name: str, startup_attempt_id: str) -> None:
    read_end, write_end = os.pipe()
    environment = os.environ.copy()
    environment[DETACH_SIGNAL_ENVIRONMENT_KEY] = str(write_end)
    try:
        try:
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "stackemic.runtime.application_service.service",
                    *_service_argv(app_name, startup_attempt_id),
                ],
                stdin=subprocess.DEVNULL,
                close_fds=True,
                pass_fds=(write_end,),
                start_new_session=True,
                env=environment,
            )
        finally:
            os.close(write_end)
        # The launcher reads this process's exit as the end of the runtime's lock
        # phase. Return only after the runtime owns the service lock, lost it, or
        # exited, never while it still imports.
        os.read(read_end, 1)
    finally:
        os.close(read_end)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stackemic-application-runtime-detacher")
    parser.add_argument("--app", required=True)
    parser.add_argument("--startup-attempt", required=True)
    parsed = parser.parse_args(argv)

    if sys.platform == "win32":
        _spawn_windows(parsed.app, parsed.startup_attempt)
    else:
        _spawn_posix(parsed.app, parsed.startup_attempt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["DETACH_SIGNAL_ENVIRONMENT_KEY", "main"]
