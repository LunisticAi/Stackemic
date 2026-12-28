"""Brand colors of the styled setup interface."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
from stackemic.tooling.setup import brand
from stackemic.tooling.setup.theme import (
    MODES,
    PLAIN,
    STYLES,
    THEME_ENV,
    palette,
    prompt_styles,
    rich_styles,
    terminal_mode,
)

BRAND_DIR = Path(brand.__file__).parent
HEX = re.compile(r"^#[0-9A-F]{6}$")


def _rgb(hex_color: str) -> str:
    return ";".join(str(int(hex_color[index : index + 2], 16)) for index in (1, 3, 5))


@pytest.mark.parametrize("mode", ["dark", "light", "plain"])
def test_theme_variable_selects_the_mode(mode: str) -> None:
    assert terminal_mode({THEME_ENV: mode.upper(), "COLORFGBG": "0;15"}) == mode


@pytest.mark.parametrize(
    ("value", "mode"),
    [
        ("15;0", "dark"),
        ("0;15", "light"),
        ("0;7", "light"),
        ("7;8", "dark"),
        ("12;default;4", "dark"),
    ],
)
def test_colorfgbg_tells_the_background(value: str, mode: str) -> None:
    assert terminal_mode({"COLORFGBG": value}) == mode


@pytest.mark.parametrize("environ", [{}, {"COLORFGBG": "default;default"}, {THEME_ENV: "neon"}])
def test_unknown_background_uses_the_dark_palette(environ: dict[str, str]) -> None:
    assert terminal_mode(environ) == "dark"


def test_generated_palettes_cover_every_role() -> None:
    assert set(brand.DARK) == set(brand.LIGHT) == set(PLAIN)
    for colors in (brand.DARK, brand.LIGHT):
        assert all(HEX.match(value) for value in colors.values())
    assert palette("dark") == brand.DARK
    assert palette("light") == brand.LIGHT
    assert palette("plain") == PLAIN


def test_generated_brand_module_matches_its_manifest() -> None:
    """The brand folder comes from design-system dispatch and is never edited here."""
    manifest = json.loads((BRAND_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["targetProfile"] == "stackemic"
    assert manifest["outputProfile"] == "setup-terminal"
    assert manifest["artifacts"] == ["terminalTheme"]
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((BRAND_DIR / name).read_bytes()).hexdigest() == digest, name


@pytest.mark.parametrize("mode", MODES)
def test_every_style_resolves_to_a_palette_color(mode: str) -> None:
    styles = rich_styles(mode)
    assert set(styles) == set(STYLES)
    for name, (role, attributes) in STYLES.items():
        assert styles[name] == " ".join([*attributes, palette(mode)[role]])


def test_every_action_and_outcome_has_a_style() -> None:
    from stackemic.tooling.setup.installers import Outcome
    from stackemic.tooling.setup.plan import Action

    for action in Action:
        assert f"setup.action.{action.value}" in STYLES
    for outcome in Outcome:
        assert f"setup.outcome.{outcome.value}" in STYLES


def test_prompts_receive_the_brand_style(monkeypatch: pytest.MonkeyPatch) -> None:
    from rich.console import Console
    from stackemic.tooling.setup import ui_rich
    from stackemic.tooling.setup.components import Environment
    from stackemic.tooling.setup.plan import Mode, Selection

    seen: list[object] = []

    class _Question:
        application = type("App", (), {"key_bindings": None})()

        def unsafe_ask(self) -> object:
            return None

    def record(*args: object, style: object = None, **kwargs: object) -> _Question:
        seen.append(style)
        return _Question()

    monkeypatch.setattr(ui_rich.questionary, "checkbox", record)
    monkeypatch.setattr(ui_rich, "component_rows", lambda environment: [])
    ui = ui_rich.RichUI(Console(record=True), mode="dark")
    assert ui.choose_components(Environment({}, {}), Selection(frozenset()), Mode.UNINSTALL) is None
    rules = dict(seen[0].style_rules)  # type: ignore[attr-defined]
    assert rules["qmark"] == f"fg:{brand.DARK['accent']} bold"


def test_prompt_styles_use_the_brand_colors() -> None:
    styles = dict(prompt_styles("dark"))
    assert styles["qmark"] == f"fg:{brand.DARK['accent']} bold"
    assert styles["pointer"] == f"fg:{brand.DARK['action']} bold"
    # Only the circle of a selected item uses this class; the title keeps its own parts.
    assert styles["selected"] == f"noreverse fg:{brand.DARK['success']} bold"
    assert styles["status-ok"] == f"fg:{brand.DARK['success']}"
    assert styles["status-warn"] == f"fg:{brand.DARK['warning']}"
    assert styles["note"] == f"fg:{brand.DARK['muted']}"
    assert dict(prompt_styles("light"))["qmark"] == f"fg:{brand.LIGHT['accent']} bold"
    assert prompt_styles("plain") == [("selected", "noreverse bold")]


def _render(mode: str) -> str:
    from rich.console import Console
    from stackemic.tooling.setup.plan import Mode
    from stackemic.tooling.setup.ui_rich import RichUI

    console = Console(record=True, width=120, force_terminal=True, color_system="truecolor")
    ui = RichUI(console, mode=mode)
    ui.header(Mode.SETUP, "0.3.0")
    ui.message("[setup.status.ok]ok[/] [setup.action.blocked]blocked[/]")
    return console.export_text(styles=True)


def test_dark_rendering_uses_the_brand_colors() -> None:
    output = _render("dark")
    for role in ("accent", "success", "danger"):
        assert f"38;2;{_rgb(brand.DARK[role])}" in output, role


def test_light_rendering_uses_the_light_palette() -> None:
    output = _render("light")
    assert f"38;2;{_rgb(brand.LIGHT['accent'])}" in output
    assert f"38;2;{_rgb(brand.DARK['accent'])}" not in output


def test_messages_get_no_automatic_highlight_colors() -> None:
    from rich.console import Console
    from stackemic.tooling.setup.ui_rich import RichUI

    console = Console(record=True, width=120, force_terminal=True, color_system="truecolor")
    RichUI(console, mode="dark").message("Log: /tmp/setup-1.log, release 0.3.0")
    assert "\x1b[" not in console.export_text(styles=True)


def test_plain_rendering_uses_no_brand_color() -> None:
    output = _render("plain")
    assert "38;2;" not in output


def _checkbox_titles(monkeypatch: pytest.MonkeyPatch, ask) -> list[object]:  # noqa: ANN001
    from rich.console import Console
    from stackemic.tooling.setup import ui_rich

    titles: list[object] = []

    class _Question:
        application = type("App", (), {"key_bindings": None})()

        def unsafe_ask(self) -> object:
            return None

    def record(*args: object, choices: list = (), **kwargs: object) -> _Question:  # type: ignore[assignment]
        titles.extend(
            choice.title
            for choice in choices
            if not isinstance(choice, ui_rich.questionary.Separator)
        )
        return _Question()

    monkeypatch.setattr(ui_rich.questionary, "checkbox", record)
    ask(ui_rich.RichUI(Console(record=True), mode="dark"))
    return titles


def test_checkbox_titles_are_styled_parts_so_selection_shows_only_in_the_circle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """questionary draws a plain-text title of a selected item in the selected color, which
    reads like a state change. Styled parts keep the title as is."""
    from stackemic.tooling.setup.components import Environment, Installed
    from stackemic.tooling.setup.plan import Mode, Selection
    from stackemic.tooling.setup.requirements import RequirementStatus

    def components(ui) -> None:  # noqa: ANN001
        ui.choose_components(environment, Selection(frozenset({"mcp"})), Mode.SETUP)

    requirements = {
        name: RequirementStatus(name, name, True, "ok", "")
        for name in ("uv", "node", "npm", "code", "server-python")
    }
    environment = Environment(requirements, {"devtools": Installed("0.3.0")})
    titles = _checkbox_titles(monkeypatch, components)
    titles += _checkbox_titles(
        monkeypatch,
        lambda ui: ui.ask_checkbox("Packs", [("web-api", "Web API", "starlette, swagger", True)]),
    )
    assert titles
    for title in titles:
        assert isinstance(title, list), title
        assert all(isinstance(part, tuple) and part[0].startswith("class:") for part in title)
    text = ["".join(part[1] for part in title) for title in titles]
    assert any("Web DevTools" in line and "installed 0.3.0" in line for line in text)
    assert any(
        line.startswith("Web API (default)") and "starlette, swagger" in line for line in text
    )
    # Preselected components show (default); the others do not.
    assert any(line.startswith("Developer MCP server") and "(default)" in line for line in text)
    assert any(line.startswith("VS Code extension") and "(default)" not in line for line in text)


def _choices(monkeypatch: pytest.MonkeyPatch, ask) -> list[object]:  # noqa: ANN001
    from rich.console import Console
    from stackemic.tooling.setup import ui_rich

    seen: list[object] = []

    class _Question:
        application = type("App", (), {"key_bindings": None})()

        def unsafe_ask(self) -> object:
            return None

    def record(*args: object, choices: list = (), **kwargs: object) -> _Question:  # type: ignore[assignment]
        seen.extend(choices)
        return _Question()

    monkeypatch.setattr(ui_rich.questionary, "checkbox", record)
    ask(ui_rich.RichUI(Console(record=True), mode="dark"))
    return seen


def test_locked_lines_stay_checked_and_are_never_an_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.setup import ui_rich

    def lines(choices: list[object]) -> list[str]:
        return [
            str(choice.title)
            for choice in choices
            if isinstance(choice, ui_rich.questionary.Separator)
        ]

    choices = _choices(
        monkeypatch,
        lambda ui: ui.ask_checkbox(
            "Plugins", [("auth", "auth", None, False)], locked=[("audit", "always included")]
        ),
    )
    assert lines(choices) == ["  [x] audit  (always included)"]
    assert [
        choice.value for choice in choices if not isinstance(choice, ui_rich.questionary.Separator)
    ] == ["auth"]


def test_select_marks_its_default_and_text_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    ui = _scripted_ui(monkeypatch, "uv")
    ui.ask_select("Manager", [("uv", "uv", None), ("pip", "pip", None)], default="pip", marked="uv")
    _, built = _Scripted.built[-1]
    titles = [choice.title for choice in built["choices"]]  # type: ignore[attr-defined]
    assert titles == ["uv (default)", "pip"]
    assert built["default"] == "pip"  # the list starts on the current answer

    ui.ask_yes_no("Install now?", default=False, marked=True)
    _, built = _Scripted.built[-1]
    assert [choice.title for choice in built["choices"]] == ["Yes (default)", "No"]  # type: ignore[attr-defined]

    ui.ask_text("Project name", default="shop")
    _, built = _Scripted.built[-1]
    assert built["message"] == "Project name (default: shop)"


def test_each_rich_step_replaces_the_previous_screen() -> None:
    from rich.console import Console
    from stackemic.tooling.setup.plan import Mode
    from stackemic.tooling.setup.ui_rich import RichUI

    console = Console(record=True, width=100, force_terminal=True)
    ui = RichUI(console, mode="dark")
    ui.header(Mode.SETUP, "0.3.0")
    console.export_text(clear=True)
    ui.step(2, 4, "Packs")
    raw = console.export_text(styles=True, clear=False)
    assert "\x1b[2J" in raw and "\x1b[H" in raw
    assert raw.index("\x1b[2J") < raw.index("Stackemic setup")
    text = console.export_text()
    assert "Stackemic setup" in text and "Step 2 of 4" in text


def test_every_prompt_line_fits_an_80_column_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wrapped question or a cut list line looks broken. Pointer and checkbox take 3 + 4."""
    from stackemic.tooling.setup import ui_rich

    questions: list[str] = []

    class _Question:
        application = type("App", (), {"key_bindings": None})()

        def unsafe_ask(self) -> object:
            return None

    def record(
        message: str, *args: object, choices: list = (), instruction: str = "", **kwargs: object
    ) -> _Question:  # type: ignore[assignment]
        questions.append(f"? {message} {instruction}")
        questions.extend(
            f"   {choice.title}"
            for choice in choices
            if isinstance(choice, ui_rich.questionary.Separator)
        )
        return _Question()

    monkeypatch.setattr(ui_rich.questionary, "checkbox", record)
    monkeypatch.setattr(ui_rich.questionary, "select", record)
    from rich.console import Console
    from stackemic.tooling.setup.components import Environment
    from stackemic.tooling.setup.plan import Mode, Selection

    monkeypatch.setattr(ui_rich, "component_rows", lambda environment: [])
    ui = ui_rich.RichUI(Console(record=True), mode="dark")
    for mode in Mode:
        ui.choose_components(Environment({}, {}), Selection(frozenset()), mode)
    ui.decide("Finish", "")
    from stackemic.tooling.agents import Agent

    ui.choose_agents(
        [
            Agent("codex", "Codex", True, True, "0.50.0", ()),
            Agent("copilot", "GitHub Copilot (VS Code)", False, False, None, ("No code found",)),
        ],
        ("codex",),
    )
    from stackemic.tooling.agents import available_skills

    ui.choose_skills(available_skills(), ("stackemic-cli",))
    from stackemic.tooling.commands.init_wizard import ADAPTER_CHOICES, MANAGER_CHOICES
    from stackemic.tooling.setup.catalog import ADAPTERS, INCLUDED_PLUGINS, PLUGINS

    ui.ask_select("Select the primary HTTP adapter.", ADAPTER_CHOICES, default="starlette")
    ui.ask_select("Select the package manager.", MANAGER_CHOICES, default="uv")
    ui.ask_yes_no("Add the TypeScript client to this project (npm)?", default=False)
    ui.ask_checkbox(
        "Select the adapters of the project.",
        [(item.id, item.id, item.summary, True) for item in ADAPTERS],
        locked=[("starlette", "primary HTTP adapter")],
    )
    ui.ask_checkbox(
        "Select the plugins of the project.",
        [(item.id, item.id, item.summary, True) for item in PLUGINS],
        locked=[(item.id, "always included") for item in INCLUDED_PLUGINS],
    )
    too_long = [line for line in questions if len(line) > 80]
    assert not too_long, too_long


class _Scripted:
    """A questionary question whose answer is fixed; it records how it was built."""

    built: list[tuple[str, dict[str, object]]] = []

    def __init__(self, kind: str, answer: object, **kwargs: object) -> None:
        self.answer = answer
        self.application = type("App", (), {"key_bindings": None})()
        _Scripted.built.append((kind, kwargs))

    def unsafe_ask(self) -> object:
        return self.answer


def _scripted_ui(monkeypatch: pytest.MonkeyPatch, answer: object):  # noqa: ANN202
    from rich.console import Console
    from stackemic.tooling.setup import ui_rich

    _Scripted.built = []
    for kind in ("text", "select", "checkbox"):
        monkeypatch.setattr(
            ui_rich.questionary,
            kind,
            lambda message, *a, k=kind, **kw: _Scripted(k, answer, message=message, **kw),
        )
    return ui_rich.RichUI(Console(record=True, width=100), mode="dark")


def test_generic_prompts_use_choices_not_free_text(monkeypatch: pytest.MonkeyPatch) -> None:
    ui = _scripted_ui(monkeypatch, "fastapi")
    choices = [("starlette", "Starlette", "Default"), ("fastapi", "FastAPI", None)]
    assert ui.ask_select("HTTP adapter", choices, default="starlette") == "fastapi"
    kind, built = _Scripted.built[-1]
    assert kind == "select"
    assert [choice.value for choice in built["choices"]] == ["starlette", "fastapi"]  # type: ignore[attr-defined]
    assert built["default"] == "starlette"

    ui = _scripted_ui(monkeypatch, ["lsp"])
    picked = ui.ask_checkbox("Tools", [("lsp", "lsp", "x", True), ("web", "web", "y", False)])
    assert picked == ("lsp",)
    kind, built = _Scripted.built[-1]
    titles = [choice.title for choice in built["choices"]]  # type: ignore[attr-defined]
    assert all(isinstance(title, list) for title in titles)  # selection shows only in [x]

    ui = _scripted_ui(monkeypatch, "no")
    assert ui.ask_yes_no("Install dependencies now?", default=True) is False
    kind, built = _Scripted.built[-1]
    assert kind == "select" and built["default"] == "yes"


def test_text_prompt_keeps_left_for_the_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    from stackemic.tooling.setup import ui_rich

    ui = _scripted_ui(monkeypatch, "shop")
    assert ui.ask_text("Project name", default="my-app") == "shop"
    kind, built = _Scripted.built[-1]
    assert kind == "text" and built["default"] == "my-app"
    keys = [
        tuple(getattr(key, "value", key) for key in binding.keys)
        for binding in ui_rich._ESCAPE_BACK.bindings
    ]
    assert keys == [("escape",)]


def test_prompt_answers_go_back_as_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from stackemic.tooling.setup.ui import BACK

    ui = _scripted_ui(monkeypatch, BACK)
    assert ui.ask_select("x", [("a", "A", None)], default="a") is BACK
    assert ui.ask_checkbox("x", [("a", "A", None, False)]) is BACK
    assert ui.ask_yes_no("x", default=True) is BACK
    assert ui.ask_text("x", default="a") is BACK


def test_the_plan_of_an_application_fits_in_80_columns() -> None:
    pytest.importorskip("questionary")
    from rich.console import Console
    from stackemic.tooling.agents import AgentChange
    from stackemic.tooling.setup import ui_rich

    console = Console(record=True, width=80)
    change = AgentChange(
        ("claude", "codex", "cursor"),
        "create",
        "mcp shop-support-dev",
        "/home/ada/.config/Code/User/globalStorage/settings/mcp.json",
    )
    ui_rich.RichUI(console, mode="dark").agent_plan("Agents", [change])

    lines = console.export_text().splitlines()
    assert max(map(len, lines)) <= 80
    assert any("create" in line for line in lines)
