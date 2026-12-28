"""Terminal interfaces of setup: the plain text interface and the shared view model."""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal, Protocol, TextIO

from ..agents import Agent, AgentChange, AgentResult, SkillInfo
from ..app_mcp import credential_rows, first_credential_text
from ..terminal import INPUT_ENDED
from .catalog import INCLUDED_IDS, INCLUDED_ORBIT_IDS
from .components import CLI, COMPONENTS, VSCODE_EXTENSION, Environment
from .installers import Outcome, StepResult
from .plan import RUNNABLE, Action, Mode, Plan, Selection, Step

# What the user chooses after the plan step of an interactive run.
Decision = Literal["run", "back", "recheck", "cancel"]
# Adapters and plugins, each in catalog order.
Extensions = tuple[tuple[str, ...], tuple[str, ...]]


class _Back(Enum):
    BACK = "back"


# A step answer that returns to the previous step. ``None`` cancels the run.
BACK = _Back.BACK
Back = Literal[_Back.BACK]


RUN_TITLES = {Mode.SETUP: "Install", Mode.UPDATE: "Update", Mode.UNINSTALL: "Uninstall"}


@dataclass(frozen=True)
class ComponentRow:
    id: str
    label: str
    status: Literal["ok", "warn"]
    requirements: tuple[str, ...]
    hints: tuple[str, ...]
    installed: str | None
    note: str
    required: bool


def component_rows(environment: Environment) -> list[ComponentRow]:
    """Describe every component with the status of each requirement. Nothing is hidden."""
    rows = []
    for item in COMPONENTS:
        statuses = [environment.requirements[requirement] for requirement in item.requirements]
        found = environment.installed.get(item.id)
        rows.append(
            ComponentRow(
                item.id,
                item.label,
                "ok" if all(status.ok for status in statuses) else "warn",
                tuple(status.summary for status in statuses),
                tuple(status.hint for status in statuses if not status.ok and status.hint),
                found.version if found else None,
                item.note,
                item.required,
            )
        )
    return rows


def next_commands(plan: Plan, results: Sequence[StepResult]) -> list[str]:
    done = {result.component for result in results if result.outcome is Outcome.DONE}
    lines = []
    if plan.mode is Mode.UNINSTALL:
        if VSCODE_EXTENSION in done:
            lines.append("Restart VS Code to apply the extension change.")
        lines.append("Install again: uvx -q stackemic setup")
        return lines
    if VSCODE_EXTENSION in done:
        lines.append("Restart VS Code to load the Stackemic extension.")
    if any("not on PATH" in warning for warning in plan.warnings):
        lines.append("Open a new shell after you run: uv tool update-shell")
    lines.append("Create a project: stackemic init my-app")
    lines.append("Update everything later: stackemic update")
    return lines


def exit_code(results: Sequence[StepResult]) -> int:
    failed = {Outcome.FAILED, Outcome.BLOCKED}
    return 1 if any(result.outcome in failed for result in results) else 0


def with_required(components: frozenset[str], defaults: Selection, mode: Mode) -> frozenset[str]:
    """Setup always installs the CLI; update keeps the CLI when it is installed."""
    if mode is Mode.SETUP or (mode is Mode.UPDATE and CLI in defaults.components):
        return components | {CLI}
    return components


def cancel_lines(mode: Mode, environment: Environment) -> list[str]:
    """What a cancelled interactive run tells the user. Nothing has changed at that point."""
    if mode is Mode.UNINSTALL:
        return ["Uninstall cancelled. Nothing was removed."]
    if mode is Mode.UPDATE:
        return ["Update cancelled. Nothing was changed."]
    lines = ["Setup cancelled. Nothing was installed."]
    if CLI not in environment.installed:
        lines.append(
            "The stackemic command is not installed yet. Run uvx -q stackemic setup to install it."
        )
    return lines


class SetupUI(Protocol):
    """The interactive run is a wizard: components, agents (when setup installs the MCP
    server), plan, then the run itself."""

    def header(self, mode: Mode, target: str) -> None: ...

    def checking(self) -> AbstractContextManager[object]: ...

    def step(self, number: int, total: int, title: str) -> None: ...

    def choose_components(
        self, environment: Environment, defaults: Selection, mode: Mode
    ) -> frozenset[str] | None: ...

    def choose_agents(
        self, found: Sequence[Agent], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None: ...

    def choose_skills(
        self, skills: Sequence[SkillInfo], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None: ...

    def ask_account(self, app: str, default: str) -> str | Back | None: ...

    def choose_apps(
        self, apps: Sequence[str], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None: ...

    def plan(self, plan: Plan) -> None: ...

    def agent_plan(self, title: str, changes: Sequence[AgentChange]) -> None: ...

    def decide(
        self, action: str, detail: str, *, back: bool = True, recheck: bool = True
    ) -> Decision: ...

    def agents_finished(self, result: AgentResult) -> None: ...

    def message(self, text: str) -> None: ...

    def step_started(self, step: Step) -> None: ...

    def step_finished(self, result: StepResult) -> None: ...

    def summary(
        self,
        plan: Plan,
        results: Sequence[StepResult],
        log_path: Path,
        agents: AgentResult | None = None,
    ) -> None: ...


def default_agents(found: Sequence[Agent]) -> tuple[str, ...]:
    """The agents that are installed and configurable: they get the developer MCP server."""
    return tuple(agent.id for agent in found if agent.installed and agent.configurable)


def agent_line(agent: Agent) -> str:
    if agent.configurable:
        state = f"installed {agent.version}" if agent.version else "installed"
        return state if agent.installed else "configuration folder found"
    return agent.reasons[0] if agent.reasons else "not found"


def decision_word(plan: Plan) -> str:
    """What the run does: the action of the mode, configure for agents only, else finish."""
    if plan.runnable:
        return RUN_TITLES[plan.mode]
    return "Configure" if plan.agent_writes else "Finish"


def decision_detail(components: int = 0, entries: int = 0) -> str:
    """What the run changes, for example ``2 components and 1 agent entry``."""
    parts = [f"{components} component{'s' if components != 1 else ''}"] if components else []
    parts += [f"{entries} agent entr{'ies' if entries != 1 else 'y'}"] if entries else []
    return " and ".join(parts)


def account_question(app: str) -> str:
    return f"Account that the agents use in {app} (empty: the only active user)"


def show_apps(ui: SetupUI, plan: Plan) -> None:
    """The part of the plan about the MCP servers of the installed apps."""
    for app in plan.apps:
        name = app.target.app
        rows = credential_rows(app)
        if rows:
            ui.message(f"Credentials of {name}:")
            for server, action, detail in rows:
                ui.message(f"  {server:<9} {action:<8} {detail}")
        if app.agents.changes:
            ui.agent_plan(f"Agents of {name}", app.agents.changes)
        for note in app.notes:
            ui.message(note)
    for target, removal in plan.app_removals:
        if removal.changes:
            ui.agent_plan(f"Agents of {target.app}", removal.changes)


def grouped_changes(changes: Sequence[AgentChange]) -> list[AgentChange]:
    """The agent rows to show: skill rows with the same agents and action become one row
    (``12 skills`` in their common folder); MCP rows and reasons stay as they are."""
    rows: list[AgentChange] = []
    groups: dict[tuple[tuple[str, ...], str, str], list[AgentChange]] = {}
    for change in changes:
        if change.resource.startswith("skill:") and not change.reason:
            groups.setdefault((change.hosts, change.action, ""), []).append(change)
        else:
            rows.append(change)
    for (hosts, action, _), members in groups.items():
        if len(members) == 1:
            rows.append(members[0])
            continue
        folder = str(Path(members[0].path).parent)
        rows.append(AgentChange(hosts, f"{len(members)} skills", action, folder))
    return rows


def agent_outcome(result: AgentResult) -> tuple[Outcome, str]:
    """The agents line of the summary: failed when an entry was not written, else done when
    something changed, else kept; with the counts of entries."""
    count = Counter(change.action for change in result.changes)
    written = count["create"] + count["update"] + count["adopt"]
    missed = count["blocked"] + count["conflict"] + count["failed"]
    parts = [
        f"{number} {word}"
        for number, word in (
            (written, "written"),
            (count["remove"], "removed"),
            (missed, "not written"),
        )
        if number
    ]
    if result.error:
        return Outcome.FAILED, ", ".join(parts) or "not written"
    if written or count["remove"]:
        return Outcome.DONE, ", ".join(parts)
    return Outcome.KEPT, f"{count['keep']} kept"


def agent_rows(changes: Sequence[AgentChange]) -> list[str]:
    rows = []
    for change in grouped_changes(changes):
        reason = f"  {change.reason}" if change.reason else ""
        hosts = ",".join(change.hosts)
        rows.append(f"  {hosts:<9} {change.action:<8} {change.resource}  {change.path}{reason}")
    return rows


def _parse_ids(raw: str, allowed: Sequence[str]) -> tuple[str, ...] | None:
    values = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
    return values if all(value in allowed for value in values) else None


_BACK_HINT = "< to go back"

_DECISIONS: dict[str, Decision] = {
    "": "run",
    "y": "run",
    "yes": "run",
    "b": "back",
    "back": "back",
    "r": "recheck",
    "recheck": "recheck",
    "n": "cancel",
    "no": "cancel",
    "q": "cancel",
}


class PlainUI:
    """Plain lines. Used without a terminal, with ``--yes``, and when ``rich`` is missing."""

    def __init__(self, stream: TextIO | None = None, *, interactive: bool = False) -> None:
        self.stream = stream or sys.stdout
        self.interactive = interactive

    def _print(self, text: str = "") -> None:
        print(text, file=self.stream)

    def _input(self, prompt: str) -> str | None:
        """One answer, or ``None`` when the input ends."""
        try:
            return input(prompt).strip()
        except EOFError:
            self._print(f"\n{INPUT_ENDED}")
            return None

    def header(self, mode: Mode, target: str) -> None:
        self._print(f"Stackemic {mode.value} {target}".rstrip())

    def checking(self) -> AbstractContextManager[object]:
        if self.interactive:
            self._print("Checking your machine ...")
        return nullcontext()

    def step(self, number: int, total: int, title: str) -> None:
        self._print(f"\nStep {number} of {total}: {title}")

    def choose_components(
        self, environment: Environment, defaults: Selection, mode: Mode
    ) -> frozenset[str] | None:
        for row in component_rows(environment):
            installed = f" (installed {row.installed})" if row.installed else ""
            self._print(f"  {row.id:<9} {row.status:<4} {row.label}{installed}")
            for hint in row.hints:
                self._print(f"            {hint}")
        ids = [item.id for item in COMPONENTS]
        default_ids = ",".join(item for item in ids if item in defaults.components)
        while True:
            raw = self._input(f"Components ({', '.join(ids)}), q to cancel [{default_ids}]: ")
            if raw is None or raw.lower() == "q":
                return None
            chosen = _parse_ids(raw or default_ids, ids)
            if chosen is not None:
                return with_required(frozenset(chosen), defaults, mode)
            self._print("Unknown component.")

    def choose_agents(
        self, found: Sequence[Agent], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None:
        for agent in found:
            self._print(f"  {agent.id:<9} {agent.label}: {agent_line(agent)}")
        allowed = [agent.id for agent in found if agent.configurable]
        while True:
            raw = self._input(
                f"Agents ({', '.join(allowed)}), - for none, {_BACK_HINT} "
                f"[{','.join(chosen) or '-'}]: "
            )
            if raw is None:
                return None
            if raw == "<":
                return BACK
            if raw == "-":
                return ()
            parsed = _parse_ids(raw, allowed) if raw else chosen
            if parsed is not None:
                return parsed
            self._print("Unknown or unavailable agent.")

    def choose_skills(
        self, skills: Sequence[SkillInfo], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None:
        for skill in skills:
            self._print(f"  {skill.id}")
        allowed = [skill.id for skill in skills]
        while True:
            raw = self._input(
                f"Skills, - for none, {_BACK_HINT} [{','.join(chosen) if chosen != tuple(allowed) else 'all'}]: "
            )
            if raw is None:
                return None
            if raw == "<":
                return BACK
            if raw == "-":
                return ()
            parsed = _parse_ids(raw, allowed) if raw else chosen
            if parsed is not None:
                return parsed
            self._print("Unknown skill.")

    def plan(self, plan: Plan) -> None:
        self._print("Plan:")
        for step in plan.steps:
            versions = ""
            if step.action in RUNNABLE or step.action is Action.KEEP:
                versions = f"{step.current or '-'} -> {step.target or '-'}  "
            self._print(f"  {step.component:<9} {step.action.value:<8} {versions}{step.reason}")
            for hint in step.hints:
                self._print(f"            {hint}")
            if step.adapters:
                self._print(f"            adapters: {', '.join(step.adapters)}")
            if step.plugins:
                self._print(f"            plugins: {', '.join(step.plugins)}")
            if step.component == CLI and step.action is not Action.SKIP:
                self._print(f"            included: {INCLUDED_IDS}")
                self._print(f"            included orbits: {INCLUDED_ORBIT_IDS}")
        if plan.agents is not None and plan.agents.changes:
            self.agent_plan("Agents", plan.agents.changes)
        show_apps(self, plan)
        for warning in plan.warnings:
            self._print(f"Warning: {warning}")

    def choose_apps(
        self, apps: Sequence[str], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None:
        while True:
            raw = self._input(
                f"Apps ({', '.join(apps)}), - for none, {_BACK_HINT} [{','.join(chosen) or '-'}]: "
            )
            if raw is None:
                return None
            if raw == "<":
                return BACK
            if raw == "-":
                return ()
            parsed = _parse_ids(raw, apps) if raw else chosen
            if parsed is not None:
                return parsed
            self._print("Unknown app.")

    def agent_plan(self, title: str, changes: Sequence[AgentChange]) -> None:
        self._print(f"{title}:")
        for row in agent_rows(changes):
            self._print(row)

    def ask_account(self, app: str, default: str) -> str | Back | None:
        self._print(first_credential_text(app))
        suffix = f" [{default}]" if default else ""
        raw = self._input(f"{account_question(app)}, {_BACK_HINT}{suffix}: ")
        if raw is None:
            return None
        return BACK if raw == "<" else raw or default

    def decide(
        self, action: str, detail: str, *, back: bool = True, recheck: bool = True
    ) -> Decision:
        offered: tuple[Decision, ...] = ("run", "cancel")
        offered += ("back",) if back else ()
        offered += ("recheck",) if recheck else ()
        choices = ["[Y]es", *(["[b]ack"] if back else []), *(["[r]echeck"] if recheck else [])]
        while True:
            raw = self._input(f"{action}? {', '.join([*choices, '[n]o'])}: ")
            if raw is None:
                return "cancel"
            if _DECISIONS.get(raw.lower()) in offered:
                return _DECISIONS[raw.lower()]

    def message(self, text: str) -> None:
        self._print(text)

    def agents_finished(self, result: AgentResult) -> None:
        self._print("Agents:")
        for row in agent_rows(result.changes):
            self._print(row)
        if result.error:
            self._print(f"  failed: {result.error}")
        for step in result.next_steps:
            self._print(f"Next: {step}")

    def step_started(self, step: Step) -> None:
        self._print(f"{step.action.value.capitalize()} {step.label} ...")

    def step_finished(self, result: StepResult) -> None:
        detail = f": {result.detail}" if result.detail else ""
        self._print(f"  {result.component} {result.outcome.value}{detail}")

    def summary(
        self,
        plan: Plan,
        results: Sequence[StepResult],
        log_path: Path,
        agents: AgentResult | None = None,
    ) -> None:
        self._print("Summary:")
        rows = [(result.component, result.outcome, result.detail) for result in results]
        if agents is not None:
            rows.append(("agents", *agent_outcome(agents)))
        for component, outcome, text in rows:
            detail = f"  {text}" if text else ""
            self._print(f"  {component:<9} {outcome.value}{detail}")
        for warning in plan.warnings:
            self._print(f"Warning: {warning}")
        self._print(f"Log: {log_path}")
        for line in next_commands(plan, results):
            self._print(line)


class QuietUI(PlainUI):
    """No terminal output. ``--json`` prints one result object instead."""

    def _print(self, text: str = "") -> None:
        del text


__all__ = [
    "RUN_TITLES",
    "ComponentRow",
    "BACK",
    "Back",
    "Decision",
    "Extensions",
    "PlainUI",
    "QuietUI",
    "SetupUI",
    "agent_line",
    "agent_rows",
    "cancel_lines",
    "component_rows",
    "decision_word",
    "agent_outcome",
    "default_agents",
    "grouped_changes",
    "exit_code",
    "next_commands",
    "with_required",
]
