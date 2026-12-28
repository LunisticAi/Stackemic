"""Setup components and detection of what is installed on the machine."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .catalog import extension_for_distribution, split
from .probe import Probe
from .requirements import NODE, NPM, SERVER_PYTHON, UV, VSCODE, RequirementStatus

CLI = "cli"
MCP = "mcp"
LSP = "lsp"
DEVTOOLS = "devtools"
VSCODE_EXTENSION = "vscode"

CLI_DISTRIBUTION = "stackemic-core"
BASE_DISTRIBUTION = "stackemic"
DEVTOOLS_PACKAGE = "@lunisticai/stackemic-devtools"
EXTENSION_ID = "stackemic.stackemic"


@dataclass(frozen=True)
class Component:
    id: str
    label: str
    requirements: tuple[str, ...]
    executable: str | None = None
    uv_tool: str | None = None
    note: str = ""
    required: bool = False


COMPONENTS: tuple[Component, ...] = (
    Component(
        CLI,
        "Stackemic CLI",
        (UV,),
        executable="stackemic",
        uv_tool=CLI_DISTRIBUTION,
        note="The stackemic command and the selected adapters and plugins.",
        required=True,
    ),
    Component(
        MCP,
        "Developer MCP server",
        (UV,),
        executable="stackemic-mcp",
        uv_tool="stackemic-mcp",
        note="The stackemic-mcp command for MCP clients.",
    ),
    Component(
        LSP,
        "Standalone language server",
        (UV,),
        executable="stackemic-lsp",
        uv_tool="stackemic-lsp",
        note="For editors other than VS Code. The VS Code extension bundles its own server.",
    ),
    Component(
        DEVTOOLS,
        "Web DevTools",
        (NODE, NPM),
        executable="stackemic-devtools",
        note="The stackemic-devtools command, installed with npm.",
    ),
    Component(
        VSCODE_EXTENSION,
        "VS Code extension",
        (VSCODE, SERVER_PYTHON),
        note="Diagnostics, routes, and the bundled language server in VS Code.",
    ),
)

COMPONENT_IDS = tuple(component.id for component in COMPONENTS)
_BY_ID = {component.id: component for component in COMPONENTS}


def component(identifier: str) -> Component:
    return _BY_ID[identifier]


@dataclass(frozen=True)
class Installed:
    version: str | None
    adapters: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    source: str = ""


@dataclass(frozen=True)
class Environment:
    """What setup found on the machine."""

    requirements: dict[str, RequirementStatus]
    installed: dict[str, Installed]
    warnings: tuple[str, ...] = ()
    tool_bin_dir: Path | None = None
    server_python: str | None = None
    tool_dir: Path | None = None

    def missing_requirements(self, identifier: str) -> list[RequirementStatus]:
        return [
            self.requirements[requirement]
            for requirement in component(identifier).requirements
            if not self.requirements[requirement].ok
        ]


_TOOL_LINE = re.compile(r"^(?P<name>[A-Za-z0-9._-]+) v(?P<version>\S+)(?P<rest>.*)$")
_WITH = re.compile(r"\[with: (?P<with>[^\]]*)\]")
_NAME = re.compile(r"^[A-Za-z0-9._-]+")


def _with_distributions(text: str) -> tuple[str, ...]:
    """Split ``uv tool list --show-with`` requirements; specifiers also contain ``, ``."""
    names: list[str] = []
    for part in (item.strip() for item in text.split(",")):
        match = _NAME.match(part)
        if match:
            names.append(match.group(0).lower().replace("_", "-"))
    return tuple(names)


def parse_uv_tool_list(output: str) -> dict[str, Installed]:
    """Parse ``uv tool list --show-with`` into installed tools and their extra packages."""
    tools: dict[str, Installed] = {}
    for line in output.splitlines():
        match = _TOOL_LINE.match(line.strip())
        if not match:
            continue
        with_match = _WITH.search(match.group("rest"))
        extras = _with_distributions(with_match.group("with")) if with_match else ()
        adapters, plugins = split(
            found.id for name in extras if (found := extension_for_distribution(name)) is not None
        )
        tools[match.group("name").lower()] = Installed(match.group("version"), adapters, plugins)
    return tools


def _npm_global_package(probe: Probe) -> Installed | None:
    result = probe.run(["npm", "ls", "--global", "--depth=0", "--json", DEVTOOLS_PACKAGE])
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return None
    package = (data.get("dependencies") or {}).get(DEVTOOLS_PACKAGE) or {}
    version = package.get("version")
    return Installed(str(version), source=str(package.get("resolved") or "")) if version else None


def _extension_version(probe: Probe) -> str | None:
    result = probe.run(["code", "--list-extensions", "--show-versions"], timeout=60)
    for line in result.stdout.splitlines():
        identifier, _, version = line.strip().partition("@")
        if identifier.lower() == EXTENSION_ID:
            return version or None
    return None


def _uv_tool_dir(probe: Probe, *flags: str) -> Path | None:
    result = probe.run(["uv", "tool", "dir", *flags], timeout=30)
    return Path(result.text) if result.ok and result.text else None


def vscode_storage_dir(system: str) -> Path:
    """Return the global storage folder of the extension in the default VS Code profile.

    The extension keeps its language server environments there. ``code
    --uninstall-extension`` does not remove this folder.
    """
    if portable := os.environ.get("VSCODE_PORTABLE"):
        user = Path(portable) / "user-data" / "User"
    elif system == "win32":
        user = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Code/User"
    elif system == "darwin":
        user = Path.home() / "Library" / "Application Support" / "Code" / "User"
    else:
        config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        user = Path(config) / "Code" / "User"
    return user / "globalStorage" / EXTENSION_ID


def _on_path(directory: Path) -> bool:
    entries = os.environ.get("PATH", "").split(os.pathsep)
    target = os.path.normcase(str(directory.resolve()))
    return any(os.path.normcase(str(Path(entry).resolve())) == target for entry in entries if entry)


def _foreign_executable(probe: Probe, item: Component, bin_dir: Path | None) -> str | None:
    """Return a PATH executable of ``item`` that uv does not own and setup does not run from."""
    found = probe.which(item.executable) if item.executable else None
    if not found:
        return None
    location = Path(found).resolve().parent
    owned = {Path(sys.prefix).resolve()} | ({bin_dir.resolve()} if bin_dir else set())
    if any(location == root or root in location.parents for root in owned):
        return None
    return found


def detect(probe: Probe, requirements: dict[str, RequirementStatus]) -> Environment:
    """Detect installed components. Only requirements that are present are queried."""
    installed: dict[str, Installed] = {}
    warnings: list[str] = []
    bin_dir: Path | None = None
    tool_dir: Path | None = None
    if requirements[UV].ok:
        tools = parse_uv_tool_list(probe.run(["uv", "tool", "list", "--show-with"]).stdout)
        for item in COMPONENTS:
            if item.uv_tool and item.uv_tool in tools:
                installed[item.id] = tools[item.uv_tool]
        bin_dir = _uv_tool_dir(probe, "--bin")
        tool_dir = _uv_tool_dir(probe)
        if bin_dir is not None and not _on_path(bin_dir):
            warnings.append(
                f"The uv tool directory {bin_dir} is not on PATH. Run: uv tool update-shell"
            )
        for item in COMPONENTS:
            if item.uv_tool and item.id not in installed:
                if foreign := _foreign_executable(probe, item, bin_dir):
                    warnings.append(
                        f"{foreign} is not owned by uv. Setup does not replace it; "
                        f"it can hide the installed {item.executable} on PATH."
                    )
    if requirements[NPM].ok:
        if package := _npm_global_package(probe):
            installed[DEVTOOLS] = package
    if requirements[VSCODE].ok:
        if version := _extension_version(probe):
            installed[VSCODE_EXTENSION] = Installed(version)
    server = requirements[SERVER_PYTHON].found if requirements[SERVER_PYTHON].ok else None
    return Environment(requirements, installed, tuple(warnings), bin_dir, server, tool_dir)


def installed_version(environment: Environment, identifier: str) -> str | None:
    found = environment.installed.get(identifier)
    return found.version if found else None


__all__ = [
    "BASE_DISTRIBUTION",
    "CLI",
    "CLI_DISTRIBUTION",
    "COMPONENTS",
    "COMPONENT_IDS",
    "DEVTOOLS",
    "DEVTOOLS_PACKAGE",
    "EXTENSION_ID",
    "LSP",
    "MCP",
    "VSCODE_EXTENSION",
    "Component",
    "Environment",
    "Installed",
    "component",
    "detect",
    "installed_version",
    "parse_uv_tool_list",
    "vscode_storage_dir",
]
