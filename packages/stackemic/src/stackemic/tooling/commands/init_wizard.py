"""The styled ``stackemic init`` wizard.

Steps: Project, HTTP adapter, Packs, Adapters, Plugins, Install, Plan. Each step replaces
the previous one and has a number. Enter goes forward; Esc goes back one step and every
answer stays. Only the project name is typed: every other step is a list, and each list
marks its default with ``(default)``. The packs only fill the Adapters and Plugins steps.
A flag given on the command line skips its step, and the numbers count only the shown
steps. ``run_wizard`` works on any ``InitScreens``; ``RichUI`` is the real one.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol, TypeVar

from stackemic.tooling.setup.catalog import (
    ADAPTERS,
    INCLUDED_PLUGINS,
    PACKS,
    PLUGINS,
    RECOMMENDED_PACKS,
    apply_packs,
    pack_contents,
    packs_within,
    split,
)
from stackemic.tooling.setup.ui import BACK, Extensions

T = TypeVar("T")

ADAPTER_CHOICES = (
    ("starlette", "Starlette", "The default HTTP adapter."),
    ("fastapi", "FastAPI", "Serves the same routes through FastAPI."),
)
MANAGER_CHOICES = (
    ("uv", "uv", "Fast installs and a lockfile."),
    ("pip", "pip", "A .venv folder with pip."),
)
DEFAULT = " (default)"
_NAME_MESSAGE = "The project name must contain a letter or number."


class InitScreens(Protocol):
    """Prompts return the answer, ``BACK``, or ``None`` (cancelled or input ended).

    ``ask_select`` marks ``marked`` with ``(default)`` and starts on ``default``;
    ``ask_checkbox`` marks its preselected items and shows ``locked`` lines as checked
    lines that cannot be cleared.
    """

    def step(self, number: int, total: int, title: str) -> None: ...

    def message(self, text: str) -> None: ...

    def ask_text(self, message: str, *, default: str, back: bool = False) -> Any: ...

    def ask_select(
        self,
        message: str,
        choices: Sequence[tuple[str, str, str | None]],
        *,
        default: str,
        marked: str | None = None,
        back: bool = True,
    ) -> Any: ...

    def ask_checkbox(
        self,
        message: str,
        choices: Sequence[tuple[str, str, str | None, bool]],
        *,
        locked: Sequence[tuple[str, str]] = (),
        back: bool = True,
    ) -> Any: ...

    def ask_yes_no(
        self, message: str, *, default: bool, marked: bool | None = None, back: bool = True
    ) -> Any: ...

    def show_lines(self, lines: Sequence[str]) -> None: ...


@dataclass(frozen=True)
class Preset:
    """Choices given as flags. A set field skips its step or its part of a step."""

    name: str | None = None
    adapter: str | None = None
    extensions: Extensions | None = None
    package_manager: str | None = None
    install: bool | None = None
    typescript: bool | None = None


@dataclass
class Answers:
    name: str
    adapter: str
    adapters: tuple[str, ...]
    plugins: tuple[str, ...]
    package_manager: str
    install: bool
    typescript: bool
    upgrade: bool = False


class _Cancel(Exception):
    pass


class _Back(Exception):
    pass


def _answer(value: Any) -> Any:
    """Turn ``None`` into a cancel and ``BACK`` into a step back."""
    if value is None:
        raise _Cancel
    if value is BACK:
        raise _Back
    return value


def default_packs(adapter: str) -> tuple[str, ...]:
    """The recommended packs; with FastAPI as the primary adapter, its pack replaces Web API."""
    if adapter == "fastapi":
        return tuple("fastapi" if pack == "web-api" else pack for pack in RECOMMENDED_PACKS)
    return RECOMMENDED_PACKS


def with_primary(adapter: str, adapters: Sequence[str]) -> tuple[str, ...]:
    """The project adapters always include the primary HTTP adapter."""
    return split([adapter, *adapters])[0]


class _Wizard:
    def __init__(self, ui: InitScreens, preset: Preset, answers: Answers, manager: str) -> None:
        self.ui = ui
        self.preset = preset
        self.answers = answers
        self.default_manager = manager
        self.packs_chosen = preset.extensions is not None

    def name(self, back: bool) -> None:
        from stackemic.tooling.commands.init import normalized_project_name

        while True:
            raw = _answer(self.ui.ask_text("Project name", default=self.answers.name, back=back))
            if name := normalized_project_name(str(raw)):
                self.answers.name = name
                return
            self.ui.message(_NAME_MESSAGE)

    def adapter(self, back: bool) -> None:
        self.answers.adapter = _answer(
            self.ui.ask_select(
                "Select the primary HTTP adapter.",
                ADAPTER_CHOICES,
                default=self.answers.adapter,
                marked="starlette",
                back=back,
            )
        )
        if not self.packs_chosen:
            adapters, self.answers.plugins = pack_contents(default_packs(self.answers.adapter))
            self.answers.adapters = adapters
        self.answers.adapters = with_primary(self.answers.adapter, self.answers.adapters)

    def packs(self, back: bool) -> None:
        present = (*self.answers.adapters, *self.answers.plugins)
        shown = packs_within(present)
        chosen = _answer(
            self.ui.ask_checkbox(
                "Select packs. They fill the next two steps.",
                [
                    (pack.id, pack.label, ", ".join(pack.contents), pack.id in shown)
                    for pack in PACKS
                ],
                back=back,
            )
        )
        adapters, self.answers.plugins = apply_packs(present, shown, chosen)
        self.answers.adapters = with_primary(self.answers.adapter, adapters)
        self.packs_chosen = True

    def adapters(self, back: bool) -> None:
        primary = self.answers.adapter
        chosen = _answer(
            self.ui.ask_checkbox(
                "Select the adapters of the project.",
                [
                    (item.id, item.id, item.summary, item.id in self.answers.adapters)
                    for item in ADAPTERS
                    if item.id != primary
                ],
                locked=[(primary, "primary HTTP adapter")],
                back=back,
            )
        )
        self.answers.adapters = with_primary(primary, chosen)

    def plugins(self, back: bool) -> None:
        self.answers.plugins = _answer(
            self.ui.ask_checkbox(
                "Select the plugins of the project.",
                [
                    (item.id, item.id, item.summary, item.id in self.answers.plugins)
                    for item in PLUGINS
                ],
                locked=[(item.id, "always included") for item in INCLUDED_PLUGINS],
                back=back,
            )
        )

    def install(self, back: bool) -> None:
        """The package manager, installation now, and the TypeScript client. Esc on a later
        question goes back to the question before it; on the first one, to the last step."""
        questions = [
            question
            for question, preset in (
                (self._manager, self.preset.package_manager),
                (self._install_now, self.preset.install),
                (self._typescript, self.preset.typescript),
            )
            if preset is None
        ]
        index = 0
        while index < len(questions):
            answer = questions[index](back or index > 0)
            if answer is BACK and index > 0:
                index -= 1
                continue
            _answer(answer)
            index += 1

    def _manager(self, back: bool) -> Any:
        answer = self.ui.ask_select(
            "Select the package manager.",
            MANAGER_CHOICES,
            default=self.answers.package_manager,
            marked=self.default_manager,
            back=back,
        )
        if answer not in (None, BACK):
            self.answers.package_manager = answer
        return answer

    def _install_now(self, back: bool) -> Any:
        answer = self.ui.ask_yes_no(
            "Install the dependencies now?", default=self.answers.install, marked=True, back=back
        )
        if answer not in (None, BACK):
            self.answers.install = bool(answer)
        return answer

    def _typescript(self, back: bool) -> Any:
        answer = self.ui.ask_yes_no(
            "Add the TypeScript client to this project (npm)?",
            default=self.answers.typescript,
            marked=False,
            back=back,
        )
        if answer not in (None, BACK):
            self.answers.typescript = bool(answer)
        return answer


def _steps(preset: Preset) -> list[str]:
    steps = []
    if preset.name is None:
        steps.append("Project")
    if preset.adapter is None:
        steps.append("HTTP adapter")
    if preset.extensions is None:
        steps.extend(["Packs", "Adapters", "Plugins"])
    if None in (preset.package_manager, preset.install, preset.typescript):
        steps.append("Install")
    steps.append("Plan")
    return steps


def run_wizard(
    ui: InitScreens,
    *,
    preset: Preset,
    default_name: str,
    default_manager: str,
    build: Callable[[Answers], T],
    plan_lines: Callable[[T], list[str]],
    outdated: Callable[[T], list[str]],
    dry_run: bool,
) -> T | None:
    """Run the steps and return the built options, or ``None`` when the user cancels."""
    adapter = preset.adapter or "starlette"
    adapters, plugins = preset.extensions or pack_contents(default_packs(adapter))
    answers = Answers(
        name=preset.name or default_name,
        adapter=adapter,
        adapters=with_primary(adapter, adapters),
        plugins=plugins,
        package_manager=preset.package_manager or default_manager,
        install=preset.install if preset.install is not None else True,
        typescript=bool(preset.typescript),
    )
    wizard = _Wizard(ui, preset, answers, default_manager)
    actions: dict[str, Callable[[bool], None]] = {
        "Project": wizard.name,
        "HTTP adapter": wizard.adapter,
        "Packs": wizard.packs,
        "Adapters": wizard.adapters,
        "Plugins": wizard.plugins,
        "Install": wizard.install,
    }
    steps = _steps(preset)
    index = 0
    while True:
        title = steps[index]
        back = index > 0
        ui.step(index + 1, len(steps), title)
        try:
            if title != "Plan":
                actions[title](back)
                index += 1
                continue
            result = _plan(ui, build(replace(answers)), plan_lines, outdated, dry_run, back)
            if result is not None:
                return result
        except _Back:
            index = max(index - 1, 0)
        except _Cancel:
            return None


def _plan(
    ui: InitScreens,
    options: T,
    plan_lines: Callable[[T], list[str]],
    outdated: Callable[[T], list[str]],
    dry_run: bool,
    back: bool,
) -> T | None:
    """Show the plan and act on the choice. ``None`` means: show the plan again."""
    ui.show_lines(plan_lines(options))
    first = (
        ("finish", "Finish: dry run, nothing is written", None)
        if dry_run
        else ("create", "Create the project", None)
    )
    choices = [first, *([("back", "Back", None)] if back else []), ("cancel", "Cancel", None)]
    choice = _answer(ui.ask_select("What next?", choices, default=first[0], back=back))
    if choice == "back":
        raise _Back
    if choice == "cancel":
        raise _Cancel
    stale = [] if dry_run else outdated(options)
    if stale and not getattr(options, "upgrade_typescript", getattr(options, "upgrade", False)):
        approval = _answer(
            ui.ask_select(
                f"Outdated dependency: {', '.join(stale)}. Update it?",
                [
                    ("update", "Update it and create the project", None),
                    ("back", "Back to the plan", None),
                    ("cancel", "Cancel", None),
                ],
                default="back",
            )
        )
        if approval == "cancel":
            raise _Cancel
        if approval == "back":
            return None
        field = "upgrade_typescript" if hasattr(options, "upgrade_typescript") else "upgrade"
        options = replace(options, **{field: True})  # type: ignore[type-var]
    return options


__all__ = [
    "ADAPTER_CHOICES",
    "DEFAULT",
    "MANAGER_CHOICES",
    "Answers",
    "InitScreens",
    "Preset",
    "default_packs",
    "run_wizard",
    "with_primary",
]
