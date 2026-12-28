"""Commands in a pseudo-terminal that nobody types into stop fast instead of waiting.

Agents often run commands in a pseudo-terminal: ``isatty()`` is true but no person answers.
Each case runs the real command in its own process. A command that cannot prompt must end
within 5 seconds of its start, and a prompt must end within 5 seconds of the end of its
input. The real machine check (uv, npm, code) runs before the first prompt, so the whole
run only has the 30-second limit against hangs.
"""

from __future__ import annotations

import os
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from stackemic.tooling.setup.bootstrap import HANDOFF_ENV
from stackemic.tooling.terminal import NO_INPUT_VARIABLES

pty = pytest.importorskip("pty")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="pseudo-terminals need a POSIX system"),
]

DEADLINE = 5.0
HANG_LIMIT = 30.0
CTRL_D = b"\x04"
COMMANDS = ("setup", "update", "uninstall")
_REPOSITORY = str(Path(__file__).resolve().parents[4])
_MAIN = f"""
import sys
sys.path.append({_REPOSITORY!r})
from packages.stackemic.tests.agent_sandbox import hide_installed_applications
hide_installed_applications()
from stackemic.tooling.cli import main
sys.exit(main(sys.argv[1:]))
"""


def _environment(tmp_path: Path, **extra: str) -> dict[str, str]:
    """A sandbox home and no coding agent on PATH: setmyvibe must never touch a real agent."""
    environment = {k: v for k, v in os.environ.items() if k not in NO_INPUT_VARIABLES}
    real_cache = subprocess.run(
        ["uv", "cache", "dir"], check=True, capture_output=True, text=True, timeout=60
    ).stdout.strip()
    # The folder of uv, such as ~/.local/bin, and /usr/bin can also hold coding agents.
    programs = tmp_path / "programs"
    programs.mkdir(exist_ok=True)
    for name in ("uv", "git", "sh"):
        program = shutil.which(name)
        if program and not (programs / name).exists():
            (programs / name).symlink_to(program)
    environment.update(
        HOME=str(tmp_path / "home"),
        PATH=str(programs),
        UV_CACHE_DIR=real_cache,
        TERM="xterm",
        UV_TOOL_DIR=str(tmp_path / "tools"),
        UV_TOOL_BIN_DIR=str(tmp_path / "bin"),
        XDG_DATA_HOME=str(tmp_path / "data"),
        XDG_STATE_HOME=str(tmp_path / "state"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        # ``update`` hands off to the newest release; stay in this checkout.
        **{HANDOFF_ENV: "1"},
        **extra,
    )
    return environment


def _run_in_terminal(
    arguments: list[str], environment: dict[str, str], cwd: Path, *, end_input_after: bytes = b""
) -> tuple[int, str, float]:
    """Run a command in a pseudo-terminal; send Ctrl-D once ``end_input_after`` is shown.

    Return the exit code, the output, and the seconds from the start (or from the first
    Ctrl-D) to the exit.
    """
    controller, terminal = pty.openpty()
    started = time.monotonic()
    measured_from = started
    process = subprocess.Popen(
        [sys.executable, "-c", _MAIN, *arguments],
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        env=environment,
        cwd=cwd,
        start_new_session=True,
    )
    os.close(terminal)
    output = b""
    try:
        while process.poll() is None and time.monotonic() - started < HANG_LIMIT:
            ready, _, _ = select.select([controller], [], [], 0.05)
            if not ready:
                continue
            try:
                output += os.read(controller, 65536)
                if end_input_after and end_input_after in output:
                    if measured_from == started:
                        measured_from = time.monotonic()
                    # macOS refuses this write when the command has already ended.
                    os.write(controller, CTRL_D)
            except OSError:
                break
        code = process.wait(timeout=max(0.1, HANG_LIMIT - (time.monotonic() - started)))
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
        pytest.fail(
            f"{arguments} still waits after {HANG_LIMIT} s:\n{output.decode(errors='replace')}"
        )
    finally:
        os.close(controller)
    return code, output.decode(errors="replace"), time.monotonic() - measured_from


@pytest.mark.parametrize("command", [*COMMANDS, "init"])
@pytest.mark.parametrize("variable", ["STACKEMIC_NO_INPUT", "CLAUDECODE", "CI"])
def test_no_input_variable_stops_without_prompting(
    tmp_path: Path, command: str, variable: str
) -> None:
    arguments = [command, str(tmp_path / "app")] if command == "init" else [command]
    code, output, elapsed = _run_in_terminal(
        arguments, _environment(tmp_path, **{variable: "1"}), tmp_path
    )
    assert code == 2, output
    assert f"{variable} is set" in output and "--yes" in output
    assert "Traceback" not in output
    assert elapsed < DEADLINE
    assert not (tmp_path / "app").exists()


@pytest.mark.parametrize(
    ("command", "prompt"),
    [
        ("setup", b"Select components"),
        ("update", b"Select the components to update"),
        ("uninstall", b"Select the components to reverse"),
    ],
)
def test_end_of_input_at_a_setup_prompt_cancels(
    tmp_path: Path, command: str, prompt: bytes
) -> None:
    code, output, elapsed = _run_in_terminal(
        [command], _environment(tmp_path), tmp_path, end_input_after=prompt
    )
    assert code == 2, output
    assert "Input ended" in output and "cancelled. Nothing was" in output
    assert "Traceback" not in output
    assert elapsed < DEADLINE
    assert not (tmp_path / "tools").exists()


def test_end_of_input_at_an_init_prompt_cancels(tmp_path: Path) -> None:
    code, output, elapsed = _run_in_terminal(
        ["init", str(tmp_path / "app")],
        _environment(tmp_path),
        tmp_path,
        end_input_after=b"Project name",
    )
    assert code == 2, output
    assert "Input ended" in output
    assert "Traceback" not in output
    assert elapsed < DEADLINE
    assert not (tmp_path / "app").exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_yes_in_a_terminal_never_prompts(tmp_path: Path, command: str) -> None:
    code, output, elapsed = _run_in_terminal(
        [command, "--yes", "--dry-run", "--only", "cli"], _environment(tmp_path), tmp_path
    )
    assert code == 0, output
    assert "Plan:" in output
    assert elapsed < HANG_LIMIT


def _uses_reverse_video(output: str) -> bool:
    """True when an SGR sequence turns on reverse video (parameter 7)."""
    for match in re.finditer(r"\x1b\[([0-9;]*)m", output):
        parameters = [int(part) for part in match.group(1).split(";") if part]
        index = 0
        while index < len(parameters):
            if parameters[index] in (38, 48):  # 38;5;N or 38;2;R;G;B: colors, not attributes
                index += 3 if parameters[index + 1 : index + 2] == [5] else 5
                continue
            if parameters[index] == 7:
                return True
            index += 1
    return False


@pytest.mark.parametrize("theme", ["dark", "light", "plain"])
def test_selected_items_are_not_drawn_in_reverse_video(tmp_path: Path, theme: str) -> None:
    """prompt_toolkit draws ``selected`` in reverse video by default, which reads like a
    highlight. A selected item must show only its filled circle."""
    environment = {
        **_environment(tmp_path, COLORTERM="truecolor", STACKEMIC_THEME=theme),
        "TERM": "tmux-256color",
    }
    code, output, _ = _run_in_terminal(
        ["setup"], environment, tmp_path, end_input_after=b"Select components"
    )
    assert code == 2, output
    # A checkbox: [x] for the preselected recommended components, [ ] for the others.
    assert "[x] " in output and "[ ] " in output, output
    assert "●" not in output and "○" not in output, output
    assert not _uses_reverse_video(output), output


@pytest.mark.parametrize(("key", "name"), [(b"\x1b", "escape"), (b"\x1b[D", "left")])
def test_escape_or_left_goes_back_one_step(tmp_path: Path, key: bytes, name: str) -> None:
    """In the styled interface, Enter goes to the next step and Esc or Left goes back: from
    the plan step to the components."""
    controller, terminal = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", _MAIN, "setup"],
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        env={**_environment(tmp_path, STACKEMIC_THEME="dark"), "TERM": "tmux-256color"},
        cwd=tmp_path,
        start_new_session=True,
    )
    os.close(terminal)
    output = b""
    script = [(b"Select components", b"\r"), (b"What next?", key), (b"Step 1 of 3", b"\x04")]
    started = time.monotonic()
    try:
        while process.poll() is None and time.monotonic() - started < HANG_LIMIT:
            if select.select([controller], [], [], 0.05)[0]:
                try:
                    output += os.read(controller, 65536)
                except OSError:
                    break
            if script and output.count(script[0][0]) >= (
                2 if script[0][0] == b"Step 1 of 3" else 1
            ):
                time.sleep(0.3)
                os.write(controller, script.pop(0)[1])
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
        os.close(controller)
    text = output.decode(errors="replace")
    assert not script, f"{name}: the step did not change:\n{text}"
    assert text.count("Step 1 of 3") >= 2, text
    assert process.returncode == 2, text


DOWN, ENTER, ESCAPE = b"\x1b[B", b"\r", b"\x1b"


def _drive(
    arguments: list[str], tmp_path: Path, script: list[tuple[bytes, int, bytes]]
) -> tuple[int, str, list]:
    """Run a styled command; for each ``(text, count, keys)``, wait until ``text`` has been
    shown ``count`` times, then send ``keys``. Return the code, the output, and what is left."""
    controller, terminal = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", _MAIN, *arguments],
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        env={**_environment(tmp_path, STACKEMIC_THEME="dark"), "TERM": "tmux-256color"},
        cwd=tmp_path,
        start_new_session=True,
    )
    os.close(terminal)
    output = b""
    started = time.monotonic()
    try:
        while process.poll() is None and time.monotonic() - started < HANG_LIMIT:
            if select.select([controller], [], [], 0.05)[0]:
                try:
                    output += os.read(controller, 65536)
                except OSError:
                    break
            if script and output.count(script[0][0]) >= script[0][1]:
                time.sleep(0.3)
                os.write(controller, script.pop(0)[2])
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
        os.close(controller)
    return process.returncode, output.decode(errors="replace"), script


_FREE_TEXT_MARKERS = (
    "[Y/n]",
    "[y/N]",
    "Primary adapter (",
    "Developer tools (",
    "Package manager (",
)


def test_init_wizard_walks_every_step_goes_back_and_creates_the_project(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    script = [
        (b"Project name", 1, ENTER),  # 1: keep the folder name
        (b"Select the primary HTTP adapter.", 1, ENTER),  # 2: Starlette
        (b"Select packs.", 1, ENTER),  # 3: recommended packs
        (b"Select the adapters of the project.", 1, ENTER),  # 4: filled by the packs
        (b"Select the plugins of the project.", 1, ENTER),  # 5
        (b"Select the package manager.", 1, ENTER),  # 6: uv
        (b"Install the dependencies now?", 1, DOWN + ENTER),  # 6: No
        (b"Add the TypeScript client", 1, ENTER),  # 6: No (default)
        (b"What next?", 1, ESCAPE),  # 7: back to step 6
        (b"Select the package manager.", 2, ENTER),
        (b"Install the dependencies now?", 2, ENTER),  # keeps No
        (b"Add the TypeScript client", 2, ENTER),
        (b"What next?", 2, ENTER),  # Create the project
    ]
    code, output, left = _drive(["init", str(target)], tmp_path, script)
    assert not left, f"stopped before {left[0][0]!r}:\n{output}"
    assert code == 0, output
    titles = ["Project", "HTTP adapter", "Packs", "Adapters", "Plugins", "Install", "Plan"]
    for number, title in enumerate(titles, start=1):
        assert f"Step {number} of 7" in output and title in output, (number, title)
    assert output.count("Step 6 of 7") >= 2  # Esc on the plan went back to the install step
    assert not any(marker in output for marker in _FREE_TEXT_MARKERS), output
    # The defaults are visible, and locked lines show what is always part of the project.
    assert "(default: shop)" in output
    assert "Starlette (default)" in output and "uv (default)" in output
    assert "[x] starlette  (primary HTTP adapter)" in output
    assert "[x] audit  (always included)" in output
    assert "Developer tools" not in output and "lsp" not in output
    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert '"stackemic-fastmcp>=' in pyproject and '"stackemic-cli>=' in pyproject
    assert not (target / ".venv").exists()  # install was No
    assert not (target / "package.json").exists()  # no TypeScript client


def test_init_wizard_skips_steps_given_as_flags(tmp_path: Path) -> None:
    target = tmp_path / "flags"
    script = [
        (b"Add the TypeScript client", 1, ENTER),
        (b"What next?", 1, DOWN + DOWN + ENTER),  # Cancel
    ]
    arguments = [
        "init",
        str(target),
        "--name",
        "flags",
        "--adapter",
        "fastapi",
        "--packs",
        "--no-install",
        "--package-manager",
        "uv",
    ]
    code, output, left = _drive(arguments, tmp_path, script)
    assert not left, output
    assert code == 2, output
    assert "Step 1 of 2" in output and "Step 2 of 2" in output, output
    assert "Select packs." not in output and "Select the package manager." not in output
    assert "Setup cancelled. Nothing was created." in output
    assert not target.exists()


def test_agents_step_comes_after_components_and_goes_back(tmp_path: Path) -> None:
    """With the MCP server selected and an agent installed, setup asks for the agents (step 2
    of 4) and Esc goes back to the components. Nothing is written."""
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    agent_bin = tmp_path / "agent-bin"
    agent_bin.mkdir()
    (agent_bin / "codex").write_text("#!/bin/sh\nexit 1\n")
    (agent_bin / "codex").chmod(0o755)
    environment = _environment(tmp_path, STACKEMIC_THEME="dark")
    environment["PATH"] = os.pathsep.join([str(agent_bin), environment["PATH"]])
    controller, terminal = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", _MAIN, "setup", "--only", "cli,mcp"],
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        env=environment,
        cwd=tmp_path,
        start_new_session=True,
    )
    os.close(terminal)
    output = b""
    script = [
        (b"Select components", 1, b"\r"),
        (b"Select the agents for Stackemic", 1, b"\x1b"),
        (b"Select components", 2, b"\x04"),
    ]
    started = time.monotonic()
    try:
        while process.poll() is None and time.monotonic() - started < HANG_LIMIT:
            if select.select([controller], [], [], 0.05)[0]:
                try:
                    output += os.read(controller, 65536)
                except OSError:
                    break
            if script and output.count(script[0][0]) >= script[0][1]:
                time.sleep(0.4)
                os.write(controller, script.pop(0)[2])
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
        os.close(controller)
    text = output.decode(errors="replace")
    assert not script, text
    assert "Step 2 of 5" in text and "Codex" in text, text
    assert process.returncode == 2, text
    assert not (home / ".codex" / "config.toml").exists()
