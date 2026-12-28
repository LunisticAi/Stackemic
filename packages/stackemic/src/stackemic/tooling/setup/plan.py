"""Pure plan builders for ``stackemic setup``, ``update``, and ``uninstall``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING

from stackemic.tooling.agents import AgentPlan

from .components import (
    CLI,
    COMPONENTS,
    DEVTOOLS,
    DEVTOOLS_PACKAGE,
    EXTENSION_ID,
    LSP,
    MCP,
    VSCODE_EXTENSION,
    Environment,
    Installed,
    component,
)
from .requirements import SERVER_PYTHON, VSCODE, RequirementStatus
from .state import AgentChoice, Before, is_reversed

if TYPE_CHECKING:
    from stackemic.tooling.app_mcp import AppPlan, Target


class Mode(str, Enum):
    SETUP = "setup"
    UPDATE = "update"
    UNINSTALL = "uninstall"


class Action(str, Enum):
    INSTALL = "install"
    UPGRADE = "upgrade"
    KEEP = "keep"
    SKIP = "skip"
    BLOCKED = "blocked"
    REMOVE = "remove"
    RESTORE = "restore"


RUNNABLE = frozenset({Action.INSTALL, Action.UPGRADE, Action.REMOVE, Action.RESTORE})


@dataclass(frozen=True)
class Selection:
    """The components to set up. The global CLI never gets adapters or plugins: application
    commands run in the project environment (see ``stackemic.tooling.project``)."""

    components: frozenset[str]
    # The coding agents that get the developer MCP server and the skills; ``None`` means the
    # defaults (the installed agents).
    agents: tuple[str, ...] | None = None
    # The packaged agent skills to install; ``None`` means every skill.
    skills: tuple[str, ...] | None = None
    # The installed apps whose MCP servers the agents get; ``None`` means the defaults.
    apps: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Unavailable:
    """A selected component whose install artifact is missing (for example, no VSIX)."""

    detail: str
    hint: str = ""


@dataclass(frozen=True)
class Step:
    component: str
    label: str
    action: Action
    target: str
    current: str | None = None
    reason: str = ""
    hints: tuple[str, ...] = ()
    adapters: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    before: Before | None = None


@dataclass(frozen=True)
class Plan:
    mode: Mode
    target: str
    steps: tuple[Step, ...]
    warnings: tuple[str, ...] = field(default_factory=tuple)
    # What setmyvibe changes in the coding agents, applied after the component steps.
    agents: AgentPlan | None = None
    # What the agents get after the run; setup saves it so that update writes it again.
    agent_choice: AgentChoice | None = None
    # The MCP servers of the installed apps: what each app gets, and the apps that lose it.
    apps: tuple[AppPlan, ...] = ()
    app_removals: tuple[tuple[Target, AgentPlan], ...] = ()

    @property
    def runnable(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.action in RUNNABLE)

    @property
    def agent_writes(self) -> int:
        """The agent entries that the run creates, updates, adopts, or removes."""
        plans = [] if self.agents is None else [self.agents]
        plans += [app.agents for app in self.apps]
        plans += [removal for _, removal in self.app_removals]
        return sum(
            change.action in {"create", "update", "adopt", "remove"}
            for plan in plans
            for change in plan.changes
        )

    @property
    def blocked(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.action is Action.BLOCKED)


def _recommended_components(environment: Environment) -> set[str]:
    """CLI, MCP server, DevTools, and the VS Code extension, or the language server without VS
    Code. A component with a missing requirement is not recommended: it would be blocked."""
    editor = VSCODE_EXTENSION if environment.requirements[VSCODE].ok else LSP
    wanted = {CLI, MCP, DEVTOOLS, editor}
    return {identifier for identifier in wanted if not environment.missing_requirements(identifier)}


def default_selection(environment: Environment, mode: Mode) -> Selection:
    """Preselect what is installed. Setup also preselects the recommended components."""
    chosen = set(environment.installed)
    if mode is Mode.SETUP:
        chosen |= _recommended_components(environment) | {CLI}
    return Selection(frozenset(chosen))


def _extras(found: Installed) -> str:
    """For example ``removes adapters cli; plugins auth``: what an older global CLI had."""
    parts = [
        f"{kind} {', '.join(names)}"
        for kind, names in (("adapters", found.adapters), ("plugins", found.plugins))
        if names
    ]
    return f"removes {'; '.join(parts)}" if parts else ""


def _step(
    environment: Environment,
    mode: Mode,
    selection: Selection,
    target: str,
    unavailable: dict[str, Unavailable],
    identifier: str,
    label: str,
) -> Step:
    found = environment.installed.get(identifier)
    current = found.version if found else None
    base = Step(identifier, label, Action.SKIP, target, current)
    if identifier not in selection.components:
        reason = "not installed" if mode is Mode.UPDATE and found is None else "not selected"
        return _with(base, Action.SKIP, reason)
    if mode is Mode.UPDATE and found is None:
        return _with(base, Action.SKIP, "not installed")
    if missing := environment.missing_requirements(identifier):
        return _with(
            base,
            Action.BLOCKED,
            "; ".join(f"requires {status.label}: {status.detail}" for status in missing),
            tuple(status.hint for status in missing if status.hint),
        )
    if found is not None and current == target:
        change = _extras(found) if identifier == CLI else ""
        if not change:
            return _with(base, Action.KEEP, "already at the target version")
        if problem := unavailable.get(identifier):
            return _blocked(base, problem)
        return _with(base, Action.UPGRADE, change)
    if problem := unavailable.get(identifier):
        return _blocked(base, problem)
    if found is None:
        return _with(base, Action.INSTALL, "not installed")
    return _with(base, Action.UPGRADE, "another release is installed")


def _with(step: Step, action: Action, reason: str, hints: tuple[str, ...] = ()) -> Step:
    return replace(step, action=action, reason=reason, hints=hints)


def _blocked(step: Step, problem: Unavailable) -> Step:
    return _with(step, Action.BLOCKED, problem.detail, (problem.hint,) if problem.hint else ())


def build_plan(
    environment: Environment,
    selection: Selection,
    *,
    mode: Mode,
    target: str,
    unavailable: dict[str, Unavailable] | None = None,
) -> Plan:
    """Return one step for every component, in install order. The CLI comes first."""
    missing = unavailable or {}
    steps = tuple(
        _step(environment, mode, selection, target, missing, item.id, item.label)
        for item in COMPONENTS
    )
    return Plan(mode, target, steps, environment.warnings)


def remove_command(identifier: str) -> list[str]:
    """Return the command that removes an installed component."""
    if identifier == DEVTOOLS:
        return ["npm", "uninstall", "--global", DEVTOOLS_PACKAGE]
    if identifier == VSCODE_EXTENSION:
        return ["code", "--uninstall-extension", EXTENSION_ID]
    return ["uv", "tool", "uninstall", str(component(identifier).uv_tool)]


def _uninstall_requirements(
    environment: Environment, identifier: str, action: Action
) -> list[RequirementStatus]:
    missing = environment.missing_requirements(identifier)
    if action is Action.REMOVE:
        missing = [status for status in missing if status.id != SERVER_PYTHON]
    return missing


def _uninstall_step(
    environment: Environment,
    records: Mapping[str, Before],
    selection: Selection,
    identifier: str,
    label: str,
) -> Step:
    found = environment.installed.get(identifier)
    before = records.get(identifier)
    base = Step(identifier, label, Action.SKIP, "", found.version if found else None)
    if before is None:
        return _with(base, Action.SKIP, "not installed by setup" if found else "not installed")
    base = replace(
        base,
        target=before.version or "",
        before=before,
        adapters=before.adapters,
        plugins=before.plugins,
    )
    if identifier not in selection.components:
        return _with(base, Action.SKIP, "not selected")
    if is_reversed(before, environment, identifier):
        state = f"at {before.version}" if before.installed else "not installed"
        return _with(base, Action.KEEP, f"already {state}, as before setup")
    action = Action.RESTORE if before.installed else Action.REMOVE
    if missing := _uninstall_requirements(environment, identifier, action):
        return _with(
            base,
            Action.BLOCKED,
            "; ".join(f"requires {status.label}: {status.detail}" for status in missing),
            tuple(status.hint for status in missing if status.hint),
        )
    if action is Action.RESTORE and before.problem:
        hint = f"To remove it instead, run: {' '.join(remove_command(identifier))}"
        return _with(
            base, Action.BLOCKED, f"cannot restore {before.version}: {before.problem}", (hint,)
        )
    if action is Action.REMOVE:
        return _with(base, Action.REMOVE, "installed by setup")
    return _with(base, Action.RESTORE, f"setup replaced {before.version}")


def build_uninstall_plan(
    environment: Environment, records: Mapping[str, Before], selection: Selection
) -> Plan:
    """Return one step for every component, in reverse install order. The CLI comes last."""
    steps = tuple(
        _uninstall_step(environment, records, selection, item.id, item.label)
        for item in reversed(COMPONENTS)
    )
    return Plan(Mode.UNINSTALL, "", steps, environment.warnings)


__all__ = [
    "RUNNABLE",
    "Action",
    "Mode",
    "Plan",
    "Selection",
    "Step",
    "Unavailable",
    "build_plan",
    "build_uninstall_plan",
    "default_selection",
    "remove_command",
]
