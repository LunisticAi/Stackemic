"""The styled ``stackemic init`` wizard: steps, skipping by flags, going back, and the plan."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from stackemic.tooling.commands.init_wizard import Answers, Preset, run_wizard
from stackemic.tooling.setup.ui import BACK

D = "<default>"


@dataclass
class FakeScreens:
    """Answers each prompt from a script and records every screen and prompt."""

    script: list[Any]
    steps: list[str] = field(default_factory=list)
    prompts: list[tuple[str, str]] = field(default_factory=list)
    shown: list[list[str]] = field(default_factory=list)
    marks: list[tuple[str, object]] = field(default_factory=list)
    locked: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    checked: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def _next(self, kind: str, message: str) -> Any:
        self.prompts.append((kind, message))
        if not self.script:
            raise AssertionError(f"no answer for {kind}: {message}")
        return self.script.pop(0)

    def step(self, number: int, total: int, title: str) -> None:
        self.steps.append(f"{number}/{total} {title}")

    def message(self, text: str) -> None:
        self.prompts.append(("message", text))

    def ask_text(self, message: str, *, default: str, back: bool = False) -> Any:
        answer = self._next("text", message)
        return default if answer == D else answer

    def ask_select(
        self,
        message: str,
        choices: Sequence[tuple[str, str, str | None]],
        *,
        default: str,
        marked: str | None = None,
        back: bool = True,
    ) -> Any:
        self.marks.append((message, default if marked is None else marked))
        answer = self._next("select", message)
        if answer == D:
            return default
        values = {value for value, *_ in choices}
        assert answer in (None, BACK) or answer in values, (answer, message)
        return answer

    def ask_checkbox(
        self,
        message: str,
        choices: Sequence[tuple[str, str, str | None, bool]],
        *,
        locked: Sequence[tuple[str, str]] = (),
        back: bool = True,
    ) -> Any:
        self.locked[message] = list(locked)
        self.checked[message] = tuple(value for value, _, _, checked in choices if checked)
        assert not {title for title, _ in locked} & {value for value, *_ in choices}, message
        answer = self._next("checkbox", message)
        return self.checked[message] if answer == D else answer

    def ask_yes_no(
        self, message: str, *, default: bool, marked: bool | None = None, back: bool = True
    ) -> Any:
        self.marks.append((message, default if marked is None else marked))
        answer = self._next("yes_no", message)
        return default if answer == D else answer

    def show_lines(self, lines: Sequence[str]) -> None:
        self.shown.append(list(lines))


PACKS = "Select packs. They fill the next two steps."
ADAPTERS = "Select the adapters of the project."
PLUGINS = "Select the plugins of the project."
ALL_DEFAULTS = [D, D, D, D, D, D, D, D, "create"]  # 1 name .. 7 install (3 questions), plan


def _run(screens: FakeScreens, preset: Preset | None = None, *, dry_run: bool = False, outdated=()):  # noqa: ANN001, ANN202
    return run_wizard(
        screens,
        preset=preset or Preset(),
        default_name="my-app",
        default_manager="uv",
        build=lambda answers: answers,
        plan_lines=lambda options: [f"Project: {options.name}"],
        outdated=lambda options: list(outdated),
        dry_run=dry_run,
    )


def test_every_step_in_order_with_the_defaults() -> None:
    screens = FakeScreens(list(ALL_DEFAULTS))
    answers = _run(screens)
    assert screens.steps == [
        "1/7 Project",
        "2/7 HTTP adapter",
        "3/7 Packs",
        "4/7 Adapters",
        "5/7 Plugins",
        "6/7 Install",
        "7/7 Plan",
    ]
    assert isinstance(answers, Answers)
    assert (answers.name, answers.adapter, answers.package_manager) == ("my-app", "starlette", "uv")
    assert (answers.install, answers.typescript) == (True, False)
    assert answers.adapters == ("starlette", "cli", "fastmcp", "swagger", "webmcp")
    assert answers.plugins == ()
    assert screens.shown == [["Project: my-app"]]


def test_packs_fill_the_adapters_and_plugins_steps() -> None:
    screens = FakeScreens([D, D, ("search", "security"), D, D, D, D, D, "create"])
    answers = _run(screens)
    assert screens.checked[ADAPTERS] == ("lancedb",)
    assert screens.checked[PLUGINS] == ("auth", "idempotency")
    assert answers is not None
    assert answers.adapters == ("starlette", "lancedb")
    assert answers.plugins == ("auth", "idempotency")


def test_primary_adapter_and_base_plugins_are_locked_lines() -> None:
    screens = FakeScreens([D, "fastapi", D, D, D, D, D, D, "create"])
    _run(screens)
    assert screens.locked[ADAPTERS] == [("fastapi", "primary HTTP adapter")]
    assert [title for title, _ in screens.locked[PLUGINS]] == [
        "audit",
        "events",
        "logging",
        "middleware",
        "ratelimit",
        "soft-delete",
        "timestamps",
    ]
    assert {reason for _, reason in screens.locked[PLUGINS]} == {"always included"}


def test_the_defaults_are_marked_even_after_a_change() -> None:
    screens = FakeScreens([D, "fastapi", D, D, D, "pip", False, True, "create"])
    _run(screens)
    marks = dict(screens.marks)
    assert marks["Select the primary HTTP adapter."] == "starlette"
    assert marks["Select the package manager."] == "uv"
    assert marks["Install the dependencies now?"] is True
    assert marks["Add the TypeScript client to this project (npm)?"] is False


def test_only_the_name_is_free_text() -> None:
    screens = FakeScreens(list(ALL_DEFAULTS))
    _run(screens)
    kinds = [kind for kind, _ in screens.prompts]
    assert kinds.count("text") == 1 and kinds[0] == "text"
    assert set(kinds) <= {"text", "select", "checkbox", "yes_no"}


def test_back_keeps_every_answer() -> None:
    screens = FakeScreens(
        [
            "shop",  # 1 name
            "fastapi",  # 2 adapter
            ("search",),  # 3 packs
            BACK,  # 4 adapters: back to the packs
            D,  # 3 packs: keeps search
            ("lancedb", "cli"),  # 4 adapters
            BACK,  # 5 plugins: back to the adapters
            D,  # 4 adapters: keeps lancedb, cli
            ("telemetry",),  # 5 plugins
            "pip",  # 6 manager
            BACK,  # 6 install now: back to the manager
            D,  # 6 manager: keeps pip
            False,  # 6 install now
            True,  # 6 TypeScript client
            BACK,  # 7 plan: back to the install step
            D,
            D,
            D,
            "create",
        ]
    )
    answers = _run(screens)
    assert answers is not None
    assert (answers.name, answers.adapter, answers.package_manager) == ("shop", "fastapi", "pip")
    assert (answers.install, answers.typescript) == (False, True)
    assert answers.adapters == ("fastapi", "cli", "lancedb")
    assert answers.plugins == ("telemetry",)
    assert screens.steps.count("3/7 Packs") == 2
    assert screens.steps.count("4/7 Adapters") == 3
    assert screens.steps.count("6/7 Install") == 2


def test_given_flags_skip_their_steps_and_renumber() -> None:
    preset = Preset(name="shop", adapter="starlette", package_manager="uv", typescript=False)
    screens = FakeScreens([D, D, D, D, "create"])
    answers = _run(screens, preset)
    assert screens.steps == ["1/5 Packs", "2/5 Adapters", "3/5 Plugins", "4/5 Install", "5/5 Plan"]
    assert [kind for kind, _ in screens.prompts] == [
        "checkbox",
        "checkbox",
        "checkbox",
        "yes_no",
        "select",
    ]
    assert answers is not None


def test_extension_flags_skip_packs_adapters_and_plugins() -> None:
    preset = Preset(extensions=(("cli",), ()), install=False, typescript=False)
    screens = FakeScreens([D, D, D, "create"])
    answers = _run(screens, preset)
    assert screens.steps == ["1/4 Project", "2/4 HTTP adapter", "3/4 Install", "4/4 Plan"]
    assert answers is not None and answers.adapters == ("starlette", "cli")


def test_an_empty_name_asks_again() -> None:
    screens = FakeScreens(["  ", "Shop API", *ALL_DEFAULTS[1:]])
    answers = _run(screens)
    assert answers is not None and answers.name == "shop-api"
    assert ("message", "The project name must contain a letter or number.") in screens.prompts


@pytest.mark.parametrize(
    "at",
    [0, 1, 2, 3, 4, 5, 8],
    ids=["name", "adapter", "packs", "adapters", "plugins", "install", "plan"],
)
def test_cancel_or_end_of_input_at_any_step_returns_none(at: int) -> None:
    script: list[Any] = list(ALL_DEFAULTS)
    script[at] = "cancel" if at == 8 else None
    assert _run(FakeScreens(script)) is None


def test_dry_run_plan_finishes_without_creating() -> None:
    screens = FakeScreens([*ALL_DEFAULTS[:-1], "finish"])
    assert _run(screens, dry_run=True) is not None
    assert screens.prompts[-1] == ("select", "What next?")


def test_an_outdated_dependency_needs_a_choice_before_create() -> None:
    screens = FakeScreens([*ALL_DEFAULTS, "back", "create", "update"])
    answers = _run(screens, outdated=("@stackemic/typescript (outside the release line)",))
    assert answers is not None and answers.upgrade is True
    assert screens.steps.count("7/7 Plan") == 2
    assert any(
        "@stackemic/typescript" in message for kind, message in screens.prompts if kind == "select"
    )
