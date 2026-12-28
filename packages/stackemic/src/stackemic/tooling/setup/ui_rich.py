"""Styled, guided terminal interface. Needs the ``stackemic-core[setup]`` extra.

Colors come from ``theme.py``: the Stackemic brand palette, or basic colors in plain mode.
Every checkbox title is a list of styled parts. questionary draws a plain-text title of a
selected item in the "selected" color, which reads like a status; with styled parts, only
the checkbox in front of the title, ``[x]`` or ``[ ]``, shows the selection.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, cast

import questionary
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent, merge_key_bindings
from questionary.prompts import common as questionary_common
from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.theme import Theme

from ..agents import Agent, AgentChange, AgentResult, SkillInfo
from ..app_mcp import first_credential_text
from ..terminal import INPUT_ENDED
from .catalog import INCLUDED_IDS, INCLUDED_ORBIT_IDS
from .components import CLI, Environment
from .installers import Outcome, StepResult
from .plan import Action, Mode, Plan, Selection, Step
from .theme import prompt_styles, rich_styles, terminal_mode
from .ui import (
    BACK,
    Back,
    Decision,
    account_question,
    agent_line,
    agent_outcome,
    component_rows,
    grouped_changes,
    next_commands,
    show_apps,
    with_required,
)

_STATUS_STYLE = {status: f"[setup.status.{status}]{status}[/]" for status in ("ok", "warn")}
# setmyvibe change status -> the setup action style that reads the same.
_AGENT_STYLE = {
    "create": "install",
    "update": "upgrade",
    "keep": "keep",
    "adopt": "keep",
    "remove": "remove",
    "blocked": "blocked",
    "conflict": "blocked",
    "failed": "blocked",
}
_ACTION_STYLE = {action: f"[setup.action.{action.value}]{action.value}[/]" for action in Action}
_TITLES = {
    Mode.SETUP: "Stackemic setup",
    Mode.UPDATE: "Stackemic update",
    Mode.UNINSTALL: "Stackemic uninstall",
}
_PROMPTS = {
    Mode.SETUP: "Select components. The CLI is always installed.",
    Mode.UPDATE: "Select the components to update.",
    Mode.UNINSTALL: "Select the components to reverse.",
}
_OUTCOME_STYLE = {
    outcome: f"[setup.outcome.{outcome.value}]{outcome.value}[/]" for outcome in Outcome
}
_NONE = "[setup.muted]-[/]"
DEFAULT_MARK = " (default)"


CHECKED = "[x]"
UNCHECKED = "[ ]"


@contextmanager
def _checkbox_marks() -> Iterator[None]:
    """Draw ``[x]`` and ``[ ]`` instead of questionary's circles while a prompt runs.

    questionary reads these module globals when it draws each choice and has no option for them.
    """
    before = (questionary_common.INDICATOR_SELECTED, questionary_common.INDICATOR_UNSELECTED)
    questionary_common.INDICATOR_SELECTED, questionary_common.INDICATOR_UNSELECTED = (
        CHECKED,
        UNCHECKED,
    )
    try:
        yield
    finally:
        questionary_common.INDICATOR_SELECTED, questionary_common.INDICATOR_UNSELECTED = before


_END_OF_INPUT = KeyBindings()


@_END_OF_INPUT.add("c-d", eager=True)
def _end_of_input(event: KeyPressEvent) -> None:
    """Ctrl-D ends the prompt. questionary ignores it by default, so the prompt would wait."""
    event.app.exit(exception=EOFError(), style="class:aborting")


_GO_BACK = KeyBindings()


@_GO_BACK.add("escape", eager=True)
@_GO_BACK.add("left")
def _go_back(event: KeyPressEvent) -> None:
    """Esc or Left goes back one step. Enter goes to the next step."""
    event.app.exit(result=BACK)


# Text fields need Left for the cursor, so only Esc goes back there.
_ESCAPE_BACK = KeyBindings()


@_ESCAPE_BACK.add("escape", eager=True)
def _escape_back(event: KeyPressEvent) -> None:
    event.app.exit(result=BACK)


_FIRST_STEP_KEYS = "(Space: select, Enter: next)"
_STEP_KEYS = "(Space: select, Enter: next, Esc: back)"
_CHOICE_KEYS = "(Enter: choose, Esc: back)"


def _table(**options: Any) -> Table:
    return Table(border_style="setup.border", header_style="setup.heading", **options)


class RichUI:
    def __init__(self, console: Console | None = None, *, mode: str | None = None) -> None:
        self.mode = mode or terminal_mode()
        # No automatic highlighting: it adds colors outside the palette.
        self.console = console or Console(highlight=False)
        self.console.push_theme(Theme(rich_styles(self.mode)))
        self._prompt_style = questionary.Style(prompt_styles(self.mode))
        self._status: Any = None
        self._header: Panel | None = None

    def _print(self, *objects: Any) -> None:
        self.console.print(*objects, highlight=False)

    def _ask(self, question: Any, *, back: bool | KeyBindings = False) -> Any:
        """Answer of one prompt, ``BACK`` when ``back`` is allowed and the user goes back, or
        ``None`` when the prompt is cancelled or its input ends. ``back`` may name the key
        bindings that go back; ``True`` means Esc or Left."""
        application = question.application
        back_keys = _GO_BACK if back is True else back or None
        bindings = [application.key_bindings, _END_OF_INPUT, back_keys]
        application.key_bindings = merge_key_bindings([item for item in bindings if item])
        try:
            with _checkbox_marks():
                return question.unsafe_ask()
        except KeyboardInterrupt:
            return None
        except EOFError:
            self._print(INPUT_ENDED)
            return None

    def header(self, mode: Mode, target: str) -> None:
        release = f"  target release [setup.release]{target}[/]" if target else ""
        title = f"[setup.title]{_TITLES[mode]}[/]{release}"
        self._header = Panel.fit(title, border_style="setup.frame")
        self._print(self._header)

    def begin(self, title: str, detail: str = "") -> None:
        """Show the header of a wizard other than setup, for example ``stackemic init``."""
        extra = f"  [setup.release]{detail}[/]" if detail else ""
        self._header = Panel.fit(f"[setup.title]{title}[/]{extra}", border_style="setup.frame")
        self._print(self._header)

    # Generic wizard prompts. Each returns the answer, BACK, or None (cancelled or input
    # ended). Only ask_text takes typed text.

    def ask_text(self, message: str, *, default: str, back: bool = False) -> Any:
        """A typed answer that starts as ``default``; the prompt names the default."""
        return self._ask(
            questionary.text(
                f"{message} (default: {default})" if default else message,
                default=default,
                style=self._prompt_style,
                instruction="(Enter: next, Esc: back)" if back else "(Enter: next)",
            ),
            back=_ESCAPE_BACK if back else False,
        )

    def ask_select(
        self,
        message: str,
        choices: Sequence[tuple[str, str, str | None]],
        *,
        default: str,
        marked: str | None = None,
        back: bool = True,
    ) -> Any:
        """``choices`` are ``(value, title, description)``. The list starts on ``default``
        and marks ``marked`` (``default`` when not given) with ``(default)``."""
        marked = default if marked is None else marked
        return self._ask(
            questionary.select(
                message,
                choices=[
                    questionary.Choice(
                        title=f"{title}{DEFAULT_MARK if value == marked else ''}",
                        value=value,
                        description=description,
                    )
                    for value, title, description in choices
                ],
                default=default,
                style=self._prompt_style,
                instruction=_CHOICE_KEYS if back else "(Enter: choose)",
            ),
            back=back,
        )

    def ask_checkbox(
        self,
        message: str,
        choices: Sequence[tuple[str, str, str | None, bool]],
        *,
        locked: Sequence[tuple[str, str]] = (),
        unavailable: Sequence[tuple[str, str]] = (),
        back: bool = True,
    ) -> Any:
        """``choices`` are ``(value, title, note, checked)``; a preselected item shows
        ``(default)``. ``locked`` are ``(title, reason)`` lines that stay checked, and
        ``unavailable`` lines that stay unchecked: both are shown, never selectable, and never
        part of the answer. Answers keep the choice order."""
        items: list[Any] = [
            questionary.Choice(
                title=[
                    ("class:text", title),
                    ("class:note", DEFAULT_MARK if checked else ""),
                    ("class:note", f"  {note}" if note else ""),
                ],
                value=value,
                checked=checked,
            )
            for value, title, note, checked in choices
        ]
        items += [
            questionary.Separator(f"  {CHECKED} {title}  ({reason})") for title, reason in locked
        ]
        items += [
            questionary.Separator(f"  {UNCHECKED} {title}  ({reason})")
            for title, reason in unavailable
        ]
        picked = self._ask(
            questionary.checkbox(
                message,
                choices=items,
                style=self._prompt_style,
                instruction=_STEP_KEYS if back else _FIRST_STEP_KEYS,
            ),
            back=back,
        )
        if picked is None or picked is BACK:
            return picked
        return tuple(value for value, *_ in choices if value in picked)

    def ask_yes_no(
        self, message: str, *, default: bool, marked: bool | None = None, back: bool = True
    ) -> Any:
        """A Yes/No list. It starts on ``default`` and marks ``marked`` with ``(default)``."""
        marked = default if marked is None else marked
        answer = self.ask_select(
            message,
            [("yes", "Yes", None), ("no", "No", None)],
            default="yes" if default else "no",
            marked="yes" if marked else "no",
            back=back,
        )
        if answer is None or answer is BACK:
            return answer
        return answer == "yes"

    def show_lines(self, lines: Sequence[str]) -> None:
        for line in lines:
            self._print(line)

    def checking(self) -> AbstractContextManager[object]:
        status = self.console.status("Checking your machine ...", spinner_style="setup.spinner")
        return cast(AbstractContextManager[object], status)

    def step(self, number: int, total: int, title: str) -> None:
        """Replace the previous step: clear the screen, then show the header and the step."""
        self.console.clear()
        if self._header is not None:
            self._print(self._header)
        self._print(
            Rule(f"[setup.title]Step {number} of {total}[/]  {title}", style="setup.border")
        )

    def choose_components(
        self, environment: Environment, defaults: Selection, mode: Mode
    ) -> frozenset[str] | None:
        choices = []
        for row in component_rows(environment):
            if row.required and mode is not Mode.UNINSTALL:
                continue
            installed = f"  installed {row.installed}" if row.installed else ""
            choices.append(
                questionary.Choice(
                    title=[
                        ("class:text", row.label),
                        ("class:text", "  "),
                        (f"class:status-{row.status}", row.status),
                        ("class:note", installed),
                        ("class:note", DEFAULT_MARK if row.id in defaults.components else ""),
                    ],
                    value=row.id,
                    checked=row.id in defaults.components,
                    description=" ".join(row.hints) or row.note or None,
                )
            )
        chosen = self._ask(
            questionary.checkbox(
                _PROMPTS[mode],
                choices=choices,
                style=self._prompt_style,
                instruction=_FIRST_STEP_KEYS,
            )
        )
        return None if chosen is None else with_required(frozenset(chosen), defaults, mode)

    def choose_agents(
        self, found: Sequence[Agent], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None:
        answer = self.ask_checkbox(
            "Select the agents for Stackemic.",
            [
                (agent.id, agent.label, agent_line(agent), agent.id in chosen)
                for agent in found
                if agent.configurable
            ],
            unavailable=[
                (agent.label, agent_line(agent)) for agent in found if not agent.configurable
            ],
        )
        return answer  # type: ignore[no-any-return]

    def choose_apps(
        self, apps: Sequence[str], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None:
        answer = self.ask_checkbox(
            "Select the apps whose MCP servers your agents get.",
            [(app, app, None, app in chosen) for app in apps],
        )
        return answer  # type: ignore[no-any-return]

    def choose_skills(
        self, skills: Sequence[SkillInfo], chosen: tuple[str, ...]
    ) -> tuple[str, ...] | Back | None:
        answer = self.ask_checkbox(
            "Select the skills to install.",
            [(skill.id, skill.id, None, skill.id in chosen) for skill in skills],
        )
        return answer  # type: ignore[no-any-return]

    def _agent_table(self, title: str, changes: Sequence[AgentChange]) -> Table:
        table = _table(title=title, title_justify="left")
        for column in ("Agent", "Action", "Entry", "File"):
            table.add_column(column, overflow="fold")
        for change in grouped_changes(changes):
            style = _AGENT_STYLE.get(change.action, "skip")
            action = f"[setup.action.{style}]{change.action}[/]"
            file = change.path + (f"\n[setup.hint]{change.reason}[/]" if change.reason else "")
            table.add_row(", ".join(change.hosts), action, change.resource, file)
        return table

    def plan(self, plan: Plan) -> None:
        table = _table(title="Plan", title_justify="left")
        table.add_column("Component")
        table.add_column("Action")
        table.add_column("Installed")
        table.add_column("Target")
        table.add_column("Reason")
        for step in plan.steps:
            reason = step.reason
            if step.adapters:
                reason += f"\n[setup.muted]adapters: {', '.join(step.adapters)}[/]"
            if step.plugins:
                reason += f"\n[setup.muted]plugins: {', '.join(step.plugins)}[/]"
            if step.component == CLI and step.action is not Action.SKIP:
                reason += f"\n[setup.muted]included: {INCLUDED_IDS}[/]"
                reason += f"\n[setup.muted]included orbits: {INCLUDED_ORBIT_IDS}[/]"
            if step.hints:
                reason += "\n[setup.hint]" + "\n".join(step.hints) + "[/]"
            table.add_row(
                step.label,
                _ACTION_STYLE[step.action],
                step.current or _NONE,
                step.target or _NONE,
                reason,
            )
        self._print(table)
        if plan.agents is not None and plan.agents.changes:
            self.agent_plan("Agents", plan.agents.changes)
        show_apps(self, plan)
        for warning in plan.warnings:
            self._print(f"[setup.hint]Warning:[/] {warning}")

    def agent_plan(self, title: str, changes: Sequence[AgentChange]) -> None:
        self._print(self._agent_table(title, changes))

    def ask_account(self, app: str, default: str) -> Any:
        self._print(f"[setup.hint]{first_credential_text(app)}[/]")
        # The question and the key hint do not fit one line of 80 columns together.
        return self.ask_text(f"{account_question(app)}\n ", default=default, back=True)

    def decide(
        self, action: str, detail: str, *, back: bool = True, recheck: bool = True
    ) -> Decision:
        run = f"{action} {detail}".rstrip()
        if action == "Finish":
            run = "Finish: nothing to change"
        choices = [questionary.Choice(f"{run}{DEFAULT_MARK}", value="run")]
        if back:
            choices.append(questionary.Choice("Back", value="back"))
        if recheck:
            choices.append(questionary.Choice("Recheck requirements", value="recheck"))
        choices.append(questionary.Choice("Cancel", value="cancel"))
        answer = self._ask(
            questionary.select(
                "What next?",
                choices=choices,
                style=self._prompt_style,
                instruction=_CHOICE_KEYS,
            ),
            back=back,
        )
        if answer is BACK:
            return "back"
        return answer if answer in ("run", "back", "recheck") else "cancel"

    def message(self, text: str) -> None:
        self._print(text)

    def agents_finished(self, result: AgentResult) -> None:
        self._print(self._agent_table("Agents", result.changes))
        if result.error:
            self._print(f"[setup.outcome.failed]failed[/]  {result.error}")
        for step in result.next_steps:
            self._print(f"Next: {step}")

    def step_started(self, step: Step) -> None:
        self._status = self.console.status(
            f"{step.action.value.capitalize()} {step.label} ...", spinner_style="setup.spinner"
        )
        self._status.start()

    def step_finished(self, result: StepResult) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None
        detail = f"  [setup.muted]{result.detail}[/]" if result.detail else ""
        self._print(f"{_OUTCOME_STYLE[result.outcome]}  {result.component}{detail}")

    def summary(
        self,
        plan: Plan,
        results: Sequence[StepResult],
        log_path: Path,
        agents: AgentResult | None = None,
    ) -> None:
        table = Table(show_header=False, box=None)
        for result in results:
            table.add_row(result.component, _OUTCOME_STYLE[result.outcome], result.detail)
        if agents is not None:
            outcome, detail = agent_outcome(agents)
            table.add_row("agents", _OUTCOME_STYLE[outcome], detail)
        lines = [*plan.warnings, f"Log: {log_path}", *next_commands(plan, results)]
        self._print(
            Panel(
                table, title="Summary", title_align="left", border_style="setup.frame", expand=False
            )
        )
        for line in lines:
            self._print(line)


__all__ = ["RichUI"]
