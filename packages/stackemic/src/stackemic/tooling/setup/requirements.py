"""System requirements of setup components.

Setup checks requirements and reports them. It never installs a system requirement.
"""

from __future__ import annotations

from dataclasses import dataclass

from packaging.version import Version

from .probe import Probe
from .release import parse_version

NODE_RANGE = ("24.18", "25")
NPM_RANGE = ("11.5.1", "12")
VSCODE_MINIMUM = "1.116.0"
SERVER_PYTHON_RANGE = ("3.11", "3.15")
_SERVER_PYTHON_CANDIDATES = (
    "python3",
    "python",
    "python3.14",
    "python3.13",
    "python3.12",
    "python3.11",
)
_PYTHON_MINOR = "import sys; print('%d.%d' % sys.version_info[:2])"

UV = "uv"
NODE = "node"
NPM = "npm"
VSCODE = "code"
SERVER_PYTHON = "server-python"


@dataclass(frozen=True)
class RequirementStatus:
    id: str
    label: str
    ok: bool
    found: str | None = None
    detail: str = ""
    hint: str = ""

    @property
    def summary(self) -> str:
        if self.ok:
            return f"{self.label} {self.found}" if self.found else self.label
        return f"{self.label}: {self.detail}"


def _hint(requirement: str, system: str) -> str:
    if requirement == UV:
        if system == "win32":
            return (
                'Install uv: powershell -ExecutionPolicy ByPass -c "irm '
                'https://astral.sh/uv/install.ps1 | iex"'
            )
        return "Install uv: curl -LsSf https://astral.sh/uv/install.sh | sh"
    if requirement in {NODE, NPM}:
        return (
            f"Install Node.js {NODE_RANGE[0]} or a newer {NODE_RANGE[0].split('.')[0]}.x "
            f"release from https://nodejs.org/, then run: npm install --global npm@{NPM_RANGE[0]}"
        )
    if requirement == VSCODE:
        return (
            f"Install VS Code {VSCODE_MINIMUM} or newer from https://code.visualstudio.com/ "
            "and put the 'code' command on PATH "
            "(Command Palette: Shell Command: Install 'code' command in PATH)."
        )
    return (
        f"Install Python {SERVER_PYTHON_RANGE[0]} to 3.14 from https://www.python.org/downloads/ "
        "and put it on PATH."
    )


_VSCODE_ON_PATH = (
    "In VS Code, run Shell Command: Install 'code' command in PATH from the Command Palette, "
    "then recheck."
)


def _versioned(
    probe: Probe,
    requirement: str,
    label: str,
    command: str,
    minimum: str,
    maximum: str | None,
) -> RequirementStatus:
    hint = _hint(requirement, probe.system)
    if not probe.which(command):
        if requirement == VSCODE and (installed := probe.vscode_install()):
            return RequirementStatus(
                requirement,
                label,
                False,
                detail=f"installed at {installed}, but the code command is not on PATH",
                hint=_VSCODE_ON_PATH,
            )
        return RequirementStatus(requirement, label, False, detail="not found on PATH", hint=hint)
    result = probe.run([command, "--version"], timeout=30)
    version = parse_version(result.text.splitlines()[0] if result.text else "")
    if not result.ok or version is None:
        return RequirementStatus(
            requirement, label, False, detail="version cannot be read", hint=hint
        )
    allowed = f">={minimum}" + (f" <{maximum}" if maximum else "")
    if version < Version(minimum) or (maximum is not None and version >= Version(maximum)):
        return RequirementStatus(
            requirement,
            label,
            False,
            found=str(version),
            detail=f"{version} found, {allowed} required",
            hint=hint,
        )
    return RequirementStatus(requirement, label, True, found=str(version))


def server_python(probe: Probe) -> tuple[str, str] | None:
    """Return ``(command, minor)`` of the Python that the VS Code extension will bootstrap."""
    lower, upper = (Version(value) for value in SERVER_PYTHON_RANGE)
    for candidate in _SERVER_PYTHON_CANDIDATES:
        if not probe.which(candidate):
            continue
        result = probe.run([candidate, "-c", _PYTHON_MINOR], timeout=30)
        version = parse_version(result.text) if result.ok else None
        if version is not None and lower <= version < upper:
            return candidate, f"{version.major}.{version.minor}"
    return None


def check_requirements(probe: Probe) -> dict[str, RequirementStatus]:
    """Check every requirement that any setup component declares."""
    statuses = [
        _versioned(probe, UV, "uv", "uv", "0.5", None),
        _versioned(probe, NODE, "Node.js", "node", *NODE_RANGE),
        _versioned(probe, NPM, "npm", "npm", *NPM_RANGE),
        _versioned(probe, VSCODE, "VS Code", "code", VSCODE_MINIMUM, None),
    ]
    found = server_python(probe)
    statuses.append(
        RequirementStatus(SERVER_PYTHON, "Python for the extension server", True, found[1])
        if found
        else RequirementStatus(
            SERVER_PYTHON,
            "Python for the extension server",
            False,
            detail=f"no Python {SERVER_PYTHON_RANGE[0]} to 3.14 found on PATH",
            hint=_hint(SERVER_PYTHON, probe.system),
        )
    )
    return {status.id: status for status in statuses}


__all__ = [
    "NODE",
    "NODE_RANGE",
    "NPM",
    "NPM_RANGE",
    "SERVER_PYTHON",
    "UV",
    "VSCODE",
    "VSCODE_MINIMUM",
    "RequirementStatus",
    "check_requirements",
    "server_python",
]
