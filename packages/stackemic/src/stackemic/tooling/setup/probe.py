"""System access for setup: executable lookup, commands, platform, and downloads.

Every setup step reaches the machine through a :class:`Probe`, so tests replace it
with a fake and never run ``uv``, ``npm``, or ``code``.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TextIO

_SYSTEMS = {"darwin": "darwin", "linux": "linux", "windows": "win32"}
_MACHINES = {"aarch64": "arm64", "amd64": "x64", "arm64": "arm64", "x86_64": "x64"}


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def text(self) -> str:
        return (self.stdout or self.stderr).strip()


class Probe(Protocol):
    system: str
    machine: str

    def which(self, name: str) -> str | None: ...

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        log: TextIO | None = None,
        timeout: float | None = None,
    ) -> CommandResult: ...

    def download(self, url: str, destination: Path) -> None: ...

    def vscode_install(self) -> str | None:
        """Where VS Code is installed when its ``code`` command is not on PATH, else ``None``."""
        ...


def _resolved_executable(argv: Sequence[str]) -> list[str]:
    """Resolve the program through PATH so Windows ``.cmd`` shims such as ``code`` start."""
    program = shutil.which(argv[0]) or argv[0]
    return [program, *argv[1:]]


class SystemProbe:
    """The real machine."""

    def __init__(self) -> None:
        self.system = _SYSTEMS.get(platform.system().lower(), platform.system().lower())
        self.machine = _MACHINES.get(platform.machine().lower(), platform.machine().lower())

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def vscode_install(self) -> str | None:
        from stackemic.tooling import agents

        if shutil.which("code") or not agents.available():
            return None
        return agents.vscode_install()

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        log: TextIO | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        if log is not None:
            log.write(f"$ {subprocess.list2cmdline(list(argv))}\n")
        try:
            completed = subprocess.run(
                _resolved_executable(argv),
                cwd=cwd,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            result = CommandResult(124, stderr=f"timed out after {timeout} seconds")
        except OSError as exc:
            result = CommandResult(127, stderr=str(exc))
        else:
            result = CommandResult(completed.returncode, completed.stdout, completed.stderr)
        if log is not None:
            log.write(result.stdout)
            log.write(result.stderr)
            log.write(f"[exit {result.returncode}]\n")
            log.flush()
        return result

    def download(self, url: str, destination: Path) -> None:
        if not url.startswith("https://"):
            raise OSError(f"refusing a download that is not https: {url}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - https only
            destination.write_bytes(response.read())


__all__ = ["CommandResult", "Probe", "SystemProbe"]
