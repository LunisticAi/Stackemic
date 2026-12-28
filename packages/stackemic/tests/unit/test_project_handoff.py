"""The global ``stackemic`` command runs application commands in the project environment."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from stackemic.tooling import cli, project
from stackemic.tooling.project import HANDOFF_ENV, find_project, handoff_command


def _project(root: Path, dependencies: str = '"stackemic>=0.3,<0.4"', extra: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "app"\nversion = "0.1.0"\ndependencies = [{dependencies}]\n{extra}',
        encoding="utf-8",
    )
    return root


def _command(argv: list[str], cwd: Path, **options: object) -> list[str] | None:
    defaults: dict[str, object] = {
        "environ": {},
        "prefix": Path("/global/tools/stackemic-core"),
        "uv": "/usr/bin/uv",
        "installs_application": lambda: False,
    }
    defaults.update(options)
    return handoff_command(argv, cwd=cwd, **defaults)  # type: ignore[arg-type]


def test_application_command_runs_in_the_nearest_project(tmp_path: Path) -> None:
    root = _project(tmp_path / "app")
    nested = root / "src" / "pkg"
    nested.mkdir(parents=True)
    assert _command(["run", "app:app"], nested) == [
        "/usr/bin/uv",
        "run",
        "--project",
        str(root),
        "stackemic",
        "run",
        "app:app",
    ]


@pytest.mark.parametrize(
    ("dependencies", "extra"),
    [
        ('"stackemic-core==0.3.0"', ""),
        ('"stackemic[mcp]>=0.3"', ""),
        ('"httpx"', '[project.optional-dependencies]\nserve = ["stackemic-starlette>=0.3"]\n'),
        ('"httpx"', '[dependency-groups]\ndev = ["stackemic>=0.3", {include-group = "x"}]\n'),
    ],
)
def test_every_kind_of_stackemic_requirement_marks_a_project(
    tmp_path: Path, dependencies: str, extra: str
) -> None:
    root = _project(tmp_path, dependencies, extra)
    assert find_project(root) == root


@pytest.mark.parametrize("argv", [["setup"], ["update", "--yes"], ["uninstall"], ["init", "x"]])
def test_machine_commands_stay_global(tmp_path: Path, argv: list[str]) -> None:
    assert _command(argv, _project(tmp_path)) is None


@pytest.mark.parametrize(
    "argv",
    [["mcp", "setup"], ["mcp", "remove", "shop"], ["mcp", "config", "--host", "codex"]],
    ids=" ".join,
)
def test_agent_commands_stay_global(tmp_path: Path, argv: list[str]) -> None:
    assert _command(argv, _project(tmp_path)) is None


def test_mcp_serve_runs_in_the_project(tmp_path: Path) -> None:
    command = _command(["mcp", "serve", "shop", "--server", "client"], _project(tmp_path))

    assert command is not None and command[-5:] == ["mcp", "serve", "shop", "--server", "client"]


@pytest.mark.parametrize(
    "argv",
    [
        ["runtime", "start", "app"],
        ["runtime", "status", "app"],
        ["runtime", "stop", "app", "--profile", "default"],
        ["runtime", "stack", "app"],
        ["runtime", "service", "status", "app"],
    ],
    ids=" ".join,
)
def test_runtime_commands_run_in_the_called_environment(tmp_path: Path, argv: list[str]) -> None:
    """A runtime command acts on the runtime of the installation that was called."""
    assert _command(argv, _project(tmp_path)) is None


def test_an_environment_that_installs_an_application_does_not_hand_off(tmp_path: Path) -> None:
    """An installed app's own command never runs the code of a source checkout."""
    assert (
        _command(["run", "app:app"], _project(tmp_path), installs_application=lambda: True) is None
    )


def test_the_application_check_runs_only_when_a_handoff_is_possible(tmp_path: Path) -> None:
    def refuse() -> bool:
        pytest.fail("the installed applications were read")

    assert _command(["run", "app:app"], tmp_path, installs_application=refuse) is None
    assert _command(["setup"], _project(tmp_path / "p"), installs_application=refuse) is None


def test_the_application_check_reads_the_application_entry_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    groups: list[str] = []

    def entry_points(*, group: str) -> tuple[object, ...]:
        groups.append(group)
        return installed

    monkeypatch.setattr(project, "entry_points", entry_points)
    installed: tuple[object, ...] = ()
    assert project.installs_application() is False
    installed = (object(),)
    assert project.installs_application() is True
    assert groups == ["stackemic.apps", "stackemic.apps"]


@pytest.mark.parametrize("argv", [[], ["--version"], ["-h"], ["--help"]])
def test_version_and_help_stay_global(tmp_path: Path, argv: list[str]) -> None:
    assert _command(argv, _project(tmp_path)) is None


def test_no_project_runs_globally(tmp_path: Path) -> None:
    assert _command(["run", "app:app"], tmp_path) is None


def test_the_nearest_pyproject_decides(tmp_path: Path) -> None:
    """A pyproject without Stackemic stops the search; a parent project is not used."""
    _project(tmp_path)
    inner = _project(tmp_path / "other", '"httpx"')
    assert find_project(inner) is None
    assert _command(["run", "app:app"], inner) is None


def test_a_broken_pyproject_runs_globally(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    assert find_project(tmp_path) is None


def test_the_project_environment_itself_does_not_hand_off(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert _command(["run", "app:app"], root, prefix=root / ".venv") is None


def test_the_guard_variable_prevents_a_second_handoff(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert _command(["run", "app:app"], root, environ={HANDOFF_ENV: "1"}) is None


def test_without_uv_the_command_runs_globally(tmp_path: Path) -> None:
    assert _command(["run", "app:app"], _project(tmp_path), uv=None) is None


def test_console_entry_hands_off_with_the_guard_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["stackemic", "openapi", "--help"])
    monkeypatch.setattr(sys, "prefix", "/global/tools/stackemic-core")
    monkeypatch.delenv(HANDOFF_ENV, raising=False)
    monkeypatch.setattr(project.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(project, "installs_application", lambda: False)
    seen: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(project, "_execute", lambda argv, env: seen.append((argv, env)) or 7)
    assert cli.main() == 7
    ((argv, env),) = seen
    assert argv[:4] == ["/usr/bin/uv", "run", "--project", str(root)]
    assert argv[4:] == ["stackemic", "openapi", "--help"]
    assert env[HANDOFF_ENV] == "1"


def test_explicit_argv_never_hands_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In-process callers such as tests pass ``argv``; only the console entry hands off."""
    monkeypatch.chdir(_project(tmp_path))
    monkeypatch.setattr(sys, "prefix", "/global/tools/stackemic-core")
    monkeypatch.setattr(project, "_execute", lambda argv, env: pytest.fail("handed off"))
    with pytest.raises(SystemExit) as raised:
        cli.main(["openapi", "--help"])
    assert raised.value.code == 0
