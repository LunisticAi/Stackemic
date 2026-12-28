"""What setup changed: the state of each component before its first change.

``stackemic setup`` and ``stackemic update`` record a component the first time they
install, upgrade, or change it. Later runs keep that first record. ``stackemic uninstall``
reads the records to bring every component back to that state: it removes what setup
installed and restores what setup replaced.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .components import (
    CLI,
    COMPONENT_IDS,
    DEVTOOLS,
    DEVTOOLS_PACKAGE,
    VSCODE_EXTENSION,
    Environment,
    component,
    vscode_storage_dir,
)
from .probe import Probe

SCHEMA = 2
RECEIPT = "uv-receipt.toml"


@dataclass(frozen=True)
class Before:
    """A component before setup first changed it. ``version`` is ``None`` when absent."""

    version: str | None = None
    adapters: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    restore: tuple[str, ...] = ()
    problem: str = ""
    storage: bool = False

    @property
    def installed(self) -> bool:
        return self.version is not None


@dataclass(frozen=True)
class AgentChoice:
    """What setup gave the coding agents. Update writes exactly this again, so an entry
    that setup could not write (a blocked agent) is written by the next update."""

    agents: tuple[str, ...]
    # The developer MCP server goes to ``agents``.
    server: bool
    # The skills that go to ``agents``; ``None`` means every packaged skill, also the skills
    # that a later release adds.
    skills: tuple[str, ...] | None


@dataclass
class SetupState:
    components: dict[str, Before] = field(default_factory=dict)
    agents: AgentChoice | None = None

    def record(self, identifier: str, before: Before) -> None:
        """Keep the first record of a component."""
        self.components.setdefault(identifier, before)

    def forget_reversed(self, environment: Environment) -> None:
        """Drop the records of components that are back at their recorded state."""
        for identifier in list(self.components):
            if is_reversed(self.components[identifier], environment, identifier):
                del self.components[identifier]


def is_reversed(before: Before, environment: Environment, identifier: str) -> bool:
    found = environment.installed.get(identifier)
    if found is None or not before.installed:
        return found is None and not before.installed
    if found.version != before.version:
        return False
    return identifier != CLI or (
        set(found.adapters) == set(before.adapters) and set(found.plugins) == set(before.plugins)
    )


_RESTORE_PREFIXES = (("uv", "tool", "install"), ("npm", "install", "--global"))


def _before(identifier: str, value: Mapping[str, Any]) -> Before:
    """Validate one record. Uninstall runs ``restore``, so only install commands pass."""
    if identifier not in COMPONENT_IDS:
        raise ValueError(f"unknown component {identifier!r}")
    restore = tuple(str(part) for part in value.get("restore", ()))
    if restore and restore[:3] not in _RESTORE_PREFIXES:
        raise ValueError(f"the restore command of {identifier} is not an install command")
    version = value.get("version")
    return Before(
        version=str(version) if version is not None else None,
        adapters=tuple(str(name) for name in value.get("adapters", ())),
        plugins=tuple(str(name) for name in value.get("plugins", ())),
        restore=restore,
        problem=str(value.get("problem", "")),
        storage=bool(value.get("storage", False)),
    )


def _choice(value: Any) -> AgentChoice | None:
    if value is None:
        return None
    from stackemic.tooling.agents import HOST_IDS

    hosts = tuple(str(host) for host in value["agents"])
    if unknown := [host for host in hosts if host not in HOST_IDS]:
        raise ValueError(f"unknown agents {unknown}")
    skills = value["skills"]
    return AgentChoice(
        hosts,
        bool(value["server"]),
        None if skills is None else tuple(str(skill) for skill in skills),
    )


def load_state(path: Path) -> SetupState:
    """Read the state file. A missing file is an empty state; a broken one raises."""
    if not path.is_file():
        return SetupState()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA:
            raise ValueError(f"unknown schema {data.get('schema')!r}")
        return SetupState(
            {
                identifier: _before(identifier, value)
                for identifier, value in data["components"].items()
            },
            _choice(data.get("agents")),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"cannot read the setup state {path}: {exc}") from exc


def save_state(path: Path, state: SetupState) -> None:
    """Write the state file, or delete it and its empty folders when nothing is recorded."""
    if not state.components and state.agents is None:
        path.unlink(missing_ok=True)
        remove_empty_folders(path.parent, levels=2)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": SCHEMA,
        "components": {key: asdict(value) for key, value in sorted(state.components.items())},
        "agents": asdict(state.agents) if state.agents else None,
    }
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def remove_empty_folders(folder: Path, *, levels: int) -> None:
    """Remove ``folder`` and up to ``levels - 1`` parents while they are empty."""
    for _ in range(levels):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


# Capture --------------------------------------------------------------------------------


class _Unrestorable(Exception):
    pass


def _local_path(location: str) -> Path:
    parsed = urlparse(location)
    if parsed.scheme == "file":
        return Path(unquote(parsed.path))
    if parsed.scheme:
        raise ValueError(location)
    return Path(location)


def _existing(location: str, what: str) -> str:
    try:
        path = _local_path(location)
    except ValueError:
        return location
    if not path.exists():
        raise _Unrestorable(f"the {what} {path} is missing")
    return location


def _requirement(entry: Mapping[str, Any]) -> tuple[list[str], bool]:
    """Render one receipt requirement. Return the argument and whether it is editable."""
    known = {"name", "extras", "specifier", "url", "path", "directory", "editable", "marker"}
    name = str(entry["name"])
    if unknown := sorted(set(entry) - known):
        raise _Unrestorable(f"the requirement {name} uses a {unknown[0]} source")
    extras = entry.get("extras") or ()
    label = f"{name}[{','.join(extras)}]" if extras else name
    marker = f" ; {entry['marker']}" if entry.get("marker") else ""
    if entry.get("url"):
        return [f"{label} @ {entry['url']}{marker}"], False
    local = entry.get("directory") or entry.get("path")
    if local:
        location = Path(str(local))
        if not location.exists():
            raise _Unrestorable(f"the source {location} of {name} is missing")
        if entry.get("editable"):
            return [str(location)], True
        return [f"{label} @ {location.as_uri()}{marker}"], False
    return [f"{label}{entry.get('specifier', '')}{marker}"], False


def _option_arguments(options: Mapping[str, Any]) -> list[str]:
    arguments: list[str] = []
    handled = {"find-links", "index-url", "extra-index-url", "index", "no-index"}
    if unknown := sorted(set(options) - handled):
        raise _Unrestorable(f"the uv option {unknown[0]} cannot be restored")
    for link in options.get("find-links", ()):
        arguments.extend(["--find-links", _existing(str(link), "find-links folder")])
    if options.get("index-url"):
        arguments.extend(["--default-index", str(options["index-url"])])
    for url in options.get("extra-index-url", ()):
        arguments.extend(["--index", str(url)])
    for index in options.get("index", ()):
        url = index.get("url") if isinstance(index, Mapping) else index
        arguments.extend(["--index", str(url)])
    if options.get("no-index"):
        arguments.append("--no-index")
    return arguments


def uv_restore_command(receipt_text: str) -> tuple[str, ...]:
    """Return the ``uv tool install`` command that recreates a receipt. Raise if impossible."""
    tool = tomllib.loads(receipt_text)["tool"]
    requirements = list(tool.get("requirements") or ())
    if not requirements:
        raise _Unrestorable("the uv receipt has no requirements")
    first, editable = _requirement(requirements[0])
    command = ["uv", "tool", "install", *(["--editable"] if editable else []), *first]
    for entry in requirements[1:]:
        rendered, with_editable = _requirement(entry)
        command.extend(["--with-editable" if with_editable else "--with", *rendered])
    if tool.get("python"):
        command.extend(["--python", str(tool["python"])])
    command.extend(_option_arguments(tool.get("options") or {}))
    return tuple(command)


def _capture_uv(environment: Environment, identifier: str, before: Before) -> Before:
    tool = component(identifier).uv_tool
    receipt = environment.tool_dir / str(tool) / RECEIPT if environment.tool_dir else None
    if receipt is None or not receipt.is_file():
        return _problem(before, f"the uv receipt of {tool} is not found")
    try:
        return _with_restore(before, uv_restore_command(receipt.read_text(encoding="utf-8")))
    except _Unrestorable as exc:
        return _problem(before, str(exc))
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        return _problem(before, f"the uv receipt of {tool} cannot be read: {exc}")


def _problem(before: Before, problem: str) -> Before:
    return replace(before, restore=(), problem=problem)


def _with_restore(before: Before, command: tuple[str, ...]) -> Before:
    return replace(before, restore=command, problem="")


def capture(probe: Probe, environment: Environment, identifier: str) -> Before:
    """Describe a component as it is now, with the command that brings it back."""
    found = environment.installed.get(identifier)
    storage = identifier == VSCODE_EXTENSION and vscode_storage_dir(probe.system).exists()
    if found is None:
        return Before(storage=storage)
    before = Before(found.version, found.adapters, found.plugins, storage=storage)
    if component(identifier).uv_tool:
        return _capture_uv(environment, identifier, before)
    if identifier == DEVTOOLS:
        if found.source.startswith("file:"):
            return _problem(before, f"{DEVTOOLS_PACKAGE} was installed from a local folder")
        command = ("npm", "install", "--global", f"{DEVTOOLS_PACKAGE}@{found.version}")
        return _with_restore(before, command)
    return before


__all__ = [
    "AgentChoice",
    "Before",
    "SetupState",
    "capture",
    "is_reversed",
    "load_state",
    "remove_empty_folders",
    "save_state",
    "uv_restore_command",
]
