from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from stackemic import __version__
from stackemic.packaging.distributions import release_line_specifier
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)
from stackemic.tooling.cli import main
from stackemic.tooling.commands.init import (
    _check_node_npm,
    _inspect_typescript,
    _merge_web_package_json,
)
from stackemic.tooling.parser import build_parser
from stackemic.tooling.setup.release import (
    ToolStatus,
    dependency_specifier,
    npm_specifier,
)
from stackemic.tooling.terminal import NO_INPUT_VARIABLES

RELEASE_LINE = release_line_specifier()


@pytest.fixture(autouse=True)
def _plain_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests drive the plain fallback with ``input()``. The styled wizard needs a real
    terminal: test_init_wizard.py and the pseudo-terminal tests cover it."""
    monkeypatch.setattr("stackemic.tooling.commands.init.has_rich_ui", lambda: False)


@pytest.fixture(autouse=True)
def _no_input_variables_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite may run inside an agent or CI: clear the variables that turn prompts off."""
    for name in NO_INPUT_VARIABLES:
        monkeypatch.delenv(name, raising=False)


class _Terminal:
    @staticmethod
    def isatty() -> bool:
        return True

    @staticmethod
    def write(text: str) -> int:
        return len(text)

    @staticmethod
    def flush() -> None:
        return None


def test_init_parser_exposes_automation_options() -> None:
    args = build_parser().parse_args(
        [
            "init",
            "demo",
            "--name",
            "demo-api",
            "--adapter",
            "fastapi",
            "--packs",
            "terminal",
            "--adapters",
            "fastmcp",
            "swagger",
            "--plugins",
            "auth",
            "--typescript",
            "--package-manager",
            "pip",
            "--no-install",
            "--yes",
        ]
    )

    assert args.command == "init"
    assert args.path == "demo"
    assert args.name == "demo-api"
    assert args.adapter == "fastapi"
    assert (args.packs, args.adapters, args.plugins) == (
        ["terminal"],
        ["fastmcp", "swagger"],
        ["auth"],
    )
    assert args.typescript is True
    assert args.package_manager == "pip"
    assert args.no_install is True
    assert args.yes is True


INITIAL_REVISION_STEP = 'alembic revision --autogenerate -m "initial schema"'


def test_init_writes_the_access_module_and_app_uses_it(tmp_path: Path, capsys) -> None:
    target = tmp_path / "access-api"

    assert main(["init", str(target), "--no-install", "--yes"]) == 0

    declared = runpy.run_path(str(target / "access.py"))["access"]
    assert declared.expand(("editor",), label="test") == ("items.read", "items.write")
    app_source = (target / "app.py").read_text()
    assert "from access import access\n" in app_source
    assert "    access=access,\n" in app_source
    assert "`access.py` declares the permissions and roles" in (target / "README.md").read_text()


def test_init_generates_selected_stackemic_project(tmp_path: Path, capsys) -> None:
    target = tmp_path / "demo-api"

    exit_code = main(
        [
            "init",
            str(target),
            "--adapter",
            "fastapi",
            "--adapters",
            "cli",
            "fastmcp",
            "swagger",
            "--no-install",
            "--yes",
        ]
    )

    assert exit_code == 0
    assert f"uv run {INITIAL_REVISION_STEP}" in capsys.readouterr().out
    assert sorted(path.name for path in target.iterdir()) == [
        ".gitignore",
        "README.md",
        "access.py",
        "alembic.ini",
        "app.py",
        "cli.py",
        "mcp.py",
        "migrations",
        "pyproject.toml",
    ]
    assert (target / "alembic.ini").is_file()
    assert (target / "migrations" / "env.py").is_file()
    assert (target / "migrations" / "script.py.mako").is_file()
    assert (target / "migrations" / "versions").is_dir()
    assert 'load_application(config, "app:api")' in (target / "migrations" / "env.py").read_text(
        encoding="utf-8"
    )

    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "demo-api"' in pyproject
    assert f'"stackemic{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-fastapi{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-cli{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-fastmcp{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-swagger{RELEASE_LINE}"' in pyproject
    assert "stackemic-lsp" not in pyproject
    assert "stackemic-mcp" not in pyproject
    assert '"uvicorn>=0.54,<1"' in pyproject
    assert "package = true" in pyproject
    assert '"demo-api-serve" = "stackemic.adapters.asgi.launcher:main"' in pyproject
    assert '"demo-api" = "stackemic.adapters.cli.launcher:main"' in pyproject
    assert '"demo-api-mcp" = "stackemic.adapters.fastmcp.launcher:main"' in pyproject
    assert f'"demo-api" = "{APPLICATION_EXPORT_VALUE}"' in pyproject
    assert f'"8-demo-api.cli" = "{ADAPTER_APPLICATION_EXPORT_VALUE}"' in pyproject
    assert f'"8-demo-api.mcp" = "{ADAPTER_APPLICATION_EXPORT_VALUE}"' in pyproject
    payload_key = application_payload_key("demo-api", "demo-api")
    wheel = tomllib.loads(pyproject)["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel == {
        "include": ["/*.py"],
        "dev-mode-dirs": ["_stackemic_applications"],
        "sources": {"": f"_stackemic_applications/{payload_key}"},
    }
    assert "mcp_server" not in pyproject
    assert "app:api" not in pyproject
    assert "cli:cli" not in pyproject

    app = (target / "app.py").read_text(encoding="utf-8")
    assert "from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic" in app
    assert "from stackemic.adapters.fastapi import FastAPIAdapter" in app
    assert "from stackemic.adapters.cli import TyperAdapter" in app
    assert "from stackemic.adapters.fastmcp import FastMCPAdapter" in app
    assert "from stackemic.adapters.swagger import SwaggerAdapter" in app
    assert "def create(self, title):" in app
    assert "def list(self):" in app
    assert 'Stackemic(\n    "demo-api",' in app
    assert 'project_key="demo-api"' not in app
    assert "adapters=[" in app
    assert "@CLI" not in app
    assert "@MCP" not in app
    assert "    @POST" in app
    assert "    @GET" in app
    assert "api.fastmcp.server" not in app

    readme = (target / "README.md").read_text(encoding="utf-8")
    assert INITIAL_REVISION_STEP in readme
    assert "alembic stamp heads" in readme
    assert "stackemic migrate revision" not in readme
    assert readme.index("uv run demo-api-serve") < readme.index(INITIAL_REVISION_STEP)
    assert "uv run demo-api-serve" in readme
    assert "`cli.py` and `mcp.py` only export native applications" in readme
    assert "uv run demo-api-mcp" in readme
    assert "stackemic tool cli install ." in readme
    assert "stackemic tool mcp install .\n" in readme
    assert "--server NAME" in readme
    assert "demo-api-mcp" in readme
    assert "one distribution with all its declared scripts" in readme
    assert "Register the MCP servers in your coding agents" in readme
    assert "fastmcp run mcp.py:mcp --skip-env" in readme
    assert "mcp_server" not in readme
    assert "own processes, create `workers.py`:" in readme
    assert 'from app import api\n\napi.workers.pool("heavy", endpoints=["Item.list"]' in readme
    # The developer decides which endpoints need a pool.
    assert not (target / "workers.py").exists()

    assert (target / "cli.py").read_text(encoding="utf-8") == (
        "from app import api\n\ncli = api.typer.application()\n"
    )
    exports = (target / "mcp.py").read_text(encoding="utf-8")
    assert exports.startswith("from app import api\n")
    assert exports.endswith("\nmcp = api.fastmcp.server()\n")
    # A generated project opens nothing, and tells how to open a server and a route.
    assert '# endpoints to every caller, use api.fastmcp.server(access="public").' in exports
    assert "@GET(auth=False)" in (target / "app.py").read_text(encoding="utf-8")
    assert "## Open a route" in readme
    assert "stackemic runtime stop demo-api" in readme
    assert "uv run demo-api-serve --port 8001" in readme
    # The revision commands work only after the first start built the tables.
    assert readme.index("## Run\n") < readme.index("## Create the first revision")


def test_init_dry_run_does_not_create_target(tmp_path: Path, capsys) -> None:
    target = tmp_path / "preview"

    assert main(["init", str(target), "--dry-run", "--yes"]) == 0

    assert not target.exists()
    output = capsys.readouterr().out
    assert "Create:" in output
    assert "pyproject.toml" in output
    assert "Install:" in output


def test_init_refuses_to_overwrite_changed_managed_file(tmp_path: Path, capsys) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    (target / "app.py").write_text("# user application\n", encoding="utf-8")

    assert main(["init", str(target), "--no-install", "--yes"]) == 1

    assert (target / "app.py").read_text(encoding="utf-8") == "# user application\n"
    assert not (target / "pyproject.toml").exists()
    assert "Refusing to overwrite" in capsys.readouterr().err


def test_init_with_same_choices_is_idempotent(tmp_path: Path) -> None:
    target = tmp_path / "repeatable"
    command = ["init", str(target), "--no-install", "--yes"]

    assert main(command) == 0
    first_contents = {
        str(path.relative_to(target)): path.read_text(encoding="utf-8")
        for path in target.rglob("*")
        if path.is_file()
    }

    assert main(command) == 0
    assert {
        str(path.relative_to(target)): path.read_text(encoding="utf-8")
        for path in target.rglob("*")
        if path.is_file()
    } == first_contents


def test_init_reports_managed_path_that_is_a_directory(tmp_path: Path, capsys) -> None:
    target = tmp_path / "existing"
    (target / "app.py").mkdir(parents=True)

    assert main(["init", str(target), "--no-install", "--yes"]) == 1

    assert not (target / "pyproject.toml").exists()
    assert "Refusing to overwrite" in capsys.readouterr().err


def test_init_reports_binary_managed_file_as_conflict(tmp_path: Path, capsys) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    (target / "app.py").write_bytes(b"\xff\xfe")

    assert main(["init", str(target), "--no-install", "--yes"]) == 1

    assert not (target / "pyproject.toml").exists()
    assert "Refusing to overwrite" in capsys.readouterr().err


def test_init_refuses_dangling_symlink_for_managed_file(tmp_path: Path, capsys) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    outside = tmp_path / "outside.py"
    (target / "app.py").symlink_to(outside)

    assert main(["init", str(target), "--no-install", "--yes"]) == 1

    assert not outside.exists()
    assert not (target / "pyproject.toml").exists()
    assert "Refusing to overwrite" in capsys.readouterr().err


def test_init_dry_run_does_not_require_selected_installer(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "preview"
    monkeypatch.setattr("shutil.which", lambda _command: None)

    assert (
        main(
            [
                "init",
                str(target),
                "--package-manager",
                "uv",
                "--dry-run",
                "--yes",
            ]
        )
        == 0
    )
    assert not target.exists()


def test_init_runs_selected_package_manager_and_doctor(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "installed"
    calls: list[tuple[list[str], Path]] = []

    def fake_run(command, *, cwd, check):
        calls.append((list(command), Path(cwd)))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert (
        main(
            [
                "init",
                str(target),
                "--package-manager",
                "pip",
                "--yes",
            ]
        )
        == 0
    )

    environment_python = (
        target / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    # No global tool installs: lsp, mcp, and the DevTools belong to stackemic setup.
    assert calls[0][0] == [sys.executable, "-m", "venv", str(target / ".venv")]
    # The project itself is installed: without it, its own commands do not exist.
    assert calls[1][0] == [str(environment_python), "-m", "pip", "install", "-e", str(target)]
    assert calls[2][0] == [
        str(environment_python),
        "-m",
        "stackemic.tooling.cli",
        "doctor",
    ]
    assert len(calls) == 3
    assert all(cwd == target for _, cwd in calls)


def test_init_interactive_flow_uses_selected_options(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "interactive"
    answers = iter(
        [
            "support-api",
            "fastapi",
            "terminal",  # packs: fill the next two prompts
            "cli,swagger",  # adapters
            "auth",  # plugins
            "pip",
            "n",  # install now
            "y",  # TypeScript client
            "y",  # create
        ]
    )

    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())

    assert main(["init", str(target)]) == 0

    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "support-api"' in pyproject
    assert f'"stackemic-fastapi{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-cli{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-swagger{RELEASE_LINE}"' in pyproject
    assert f'"stackemic-auth{RELEASE_LINE}"' in pyproject
    assert "stackemic-fastmcp" not in pyproject
    package = json.loads((target / "package.json").read_text(encoding="utf-8"))
    assert set(package["devDependencies"]) == {"@lunisticai/stackemic"}


def test_init_requires_yes_when_input_is_not_interactive(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    target = tmp_path / "automation"

    class _NonInteractiveInput:
        @staticmethod
        def isatty() -> bool:
            return False

    monkeypatch.setattr(sys, "stdin", _NonInteractiveInput())

    assert main(["init", str(target), "--no-install"]) == 2
    assert not target.exists()
    assert "--yes" in capsys.readouterr().err


def test_init_requires_yes_when_output_is_not_a_terminal(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    target = tmp_path / "piped"
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail(f"prompted: {prompt}"))
    assert main(["init", str(target), "--no-install"]) == 2
    assert not target.exists()
    assert "stdout is not a terminal" in capsys.readouterr().err


@pytest.mark.parametrize("variable", ["CI", "STACKEMIC_NO_INPUT", "CLAUDECODE"])
def test_init_in_a_terminal_with_no_input_variable_never_prompts(
    tmp_path: Path, monkeypatch, capsys, variable: str
) -> None:
    target = tmp_path / "agent"
    monkeypatch.setenv(variable, "1")
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail(f"prompted: {prompt}"))
    assert main(["init", str(target), "--no-install"]) == 2
    assert not target.exists()
    error = capsys.readouterr().err
    assert f"{variable} is set" in error and "--yes" in error


@pytest.mark.parametrize("answered", [0, 8], ids=["first-prompt", "final-confirmation"])
def test_init_end_of_input_cancels_without_traceback(
    tmp_path: Path, monkeypatch, capsys, answered: int
) -> None:
    target = tmp_path / "ended"
    answers = iter(["support-api", "starlette", "", "", "", "uv", "n", ""][:answered])

    def answer(prompt: str) -> str:
        for value in answers:
            return value
        raise EOFError

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    assert main(["init", str(target)]) == 2
    assert not target.exists()
    assert "Input ended" in capsys.readouterr().err


def _pyproject_dependencies(target: Path) -> list[str]:
    return tomllib.loads((target / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]


def test_init_yes_uses_the_recommended_packs(tmp_path: Path) -> None:
    target = tmp_path / "recommended"
    assert main(["init", str(target), "--no-install", "--yes"]) == 0
    names = {item.split(">=")[0] for item in _pyproject_dependencies(target)}
    assert {
        "stackemic",
        "stackemic-starlette",
        "stackemic-swagger",
        "stackemic-fastmcp",
        "stackemic-webmcp",
        "stackemic-cli",
    } <= names
    assert "stackemic-fastapi" not in names
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "- Adapters: starlette, cli, fastmcp, swagger, webmcp" in readme
    assert "always included: audit, events, logging" in readme
    assert "- Orbits: commands, files, git, projects are installed" in readme


def test_init_with_fastapi_recommends_the_fastapi_pack(tmp_path: Path) -> None:
    target = tmp_path / "fast"
    assert main(["init", str(target), "--adapter", "fastapi", "--no-install", "--yes"]) == 0
    names = {item.split(">=")[0] for item in _pyproject_dependencies(target)}
    assert "stackemic-fastapi" in names and "stackemic-starlette" not in names


def test_init_flags_give_exactly_their_union(tmp_path: Path) -> None:
    target = tmp_path / "flags"
    code = main(
        [
            "init",
            str(target),
            "--packs",
            "search",
            "--plugins",
            "auth",
            "caching",
            "--no-install",
            "--yes",
        ]
    )
    assert code == 0
    names = {item.split(">=")[0] for item in _pyproject_dependencies(target)}
    assert names == {
        "stackemic",
        "stackemic-starlette",
        "uvicorn",
        "stackemic-lancedb",
        "stackemic-auth",
        "stackemic-caching",
    }


def test_init_empty_packs_keeps_the_project_minimal(tmp_path: Path) -> None:
    target = tmp_path / "minimal"
    assert main(["init", str(target), "--packs", "--no-install", "--yes"]) == 0
    names = {item.split(">=")[0] for item in _pyproject_dependencies(target)}
    assert names == {"stackemic", "stackemic-starlette", "uvicorn"}
    assert not (target / "cli.py").exists() and not (target / "mcp.py").exists()


@pytest.mark.parametrize("flag", ["--features", "--plugins audit"])
def test_init_rejects_removed_and_base_plugin_choices(flag: str) -> None:
    """--features is gone; a base plugin is always included, so it is never a choice."""
    with pytest.raises(SystemExit):
        build_parser().parse_args(["init", "demo", *flag.split(), "--yes"])


def test_plain_fallback_asks_packs_adapters_and_plugins_apart(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "plain"
    prompts: list[str] = []
    answers = iter(["plain", "starlette", "search", "", "telemetry", "uv", "n", "", "y"])

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    assert main(["init", str(target)]) == 0
    assert prompts[2].startswith("Packs (") and "[web-api,agents,terminal]" in prompts[2]
    # The packs fill the defaults of the next prompts; the primary adapter is not offered.
    assert prompts[3].startswith("Adapters (fastapi,") and prompts[3].endswith("[lancedb]: ")
    assert "starlette" not in prompts[3].split("(")[1].split(")")[0]
    assert prompts[4].startswith("Plugins (auth,")
    assert prompts[7].startswith("Add the TypeScript client")
    names = {item.split(">=")[0] for item in _pyproject_dependencies(target)}
    assert {"stackemic-starlette", "stackemic-lancedb", "stackemic-telemetry"} <= names
    assert not (target / "package.json").exists()


@pytest.mark.parametrize("flag", ["--tools", "--upgrade-tools"])
def test_init_offers_no_global_tools(flag: str) -> None:
    """lsp, mcp, and the DevTools are global tools: stackemic setup installs them."""
    with pytest.raises(SystemExit):
        build_parser().parse_args(["init", "demo", flag, "lsp", "--yes"])


def test_init_typescript_flag_is_yes_or_no() -> None:
    assert build_parser().parse_args(["init", "demo"]).typescript is None
    assert build_parser().parse_args(["init", "demo", "--typescript"]).typescript is True
    assert build_parser().parse_args(["init", "demo", "--no-typescript"]).typescript is False


def test_init_project_adapters_always_include_the_primary_adapter(tmp_path: Path) -> None:
    target = tmp_path / "primary"
    assert (
        main(
            [
                "init",
                str(target),
                "--adapter",
                "fastapi",
                "--packs",
                "search",
                "--no-install",
                "--yes",
            ]
        )
        == 0
    )
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "- Adapters: fastapi, lancedb" in readme


def test_init_end_of_input_at_the_packs_prompt_cancels(tmp_path: Path, monkeypatch, capsys) -> None:
    target = tmp_path / "ended-packs"
    answers = iter(["ended", "starlette"])

    def answer(prompt: str) -> str:
        for value in answers:
            return value
        raise EOFError

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    assert main(["init", str(target)]) == 2
    assert not target.exists()
    assert "Input ended" in capsys.readouterr().err


def test_dependency_specifier_follows_installed_release_line(monkeypatch) -> None:
    monkeypatch.setattr("stackemic.version.__version__", "4.7.2")
    assert dependency_specifier("stackemic") == "stackemic>=4.7,<4.8"
    assert npm_specifier() == ">=4.7.0 <4.8.0"


def test_web_package_merge_preserves_content_and_detects_conflict(tmp_path: Path) -> None:
    manifest = tmp_path / "package.json"
    manifest.write_text(
        json.dumps({"name": "demo", "scripts": {"test": "x"}, "devDependencies": {}}),
        encoding="utf-8",
    )
    _merge_web_package_json(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["scripts"] == {"test": "x"}
    # Only the TypeScript client: the DevTools are a global tool from stackemic setup.
    assert set(data["devDependencies"]) == {"@lunisticai/stackemic"}


def test_web_package_merge_rejects_malformed_and_symlink(tmp_path: Path) -> None:
    malformed = tmp_path / "bad.json"
    malformed.write_text("{", encoding="utf-8")
    try:
        _merge_web_package_json(malformed)
    except ValueError:
        pass
    else:
        raise AssertionError("malformed manifest must fail")
    link = tmp_path / "package.json"
    link.symlink_to(malformed)
    try:
        _merge_web_package_json(link)
    except ValueError:
        pass
    else:
        raise AssertionError("symlink manifest must fail")


def test_web_status_requires_installed_node_modules(tmp_path: Path) -> None:
    manifest = tmp_path / "package.json"
    manifest.write_text(
        json.dumps({"devDependencies": {"@lunisticai/stackemic": f"^{__version__}"}}),
        encoding="utf-8",
    )
    assert _inspect_typescript(tmp_path).status is ToolStatus.MISSING
    for package in ("@lunisticai/stackemic",):
        package_manifest = tmp_path / "node_modules" / package / "package.json"
        package_manifest.parent.mkdir(parents=True, exist_ok=True)
        package_manifest.write_text(json.dumps({"version": __version__}), encoding="utf-8")
    assert _inspect_typescript(tmp_path).status is ToolStatus.COMPATIBLE
    (tmp_path / "node_modules" / "@lunisticai" / "stackemic" / "package.json").write_text(
        json.dumps({"version": "0.2.0"}), encoding="utf-8"
    )
    assert _inspect_typescript(tmp_path).status is ToolStatus.OUTDATED


def test_web_status_accepts_missing_or_partial_configuration_as_missing(tmp_path: Path) -> None:
    manifest = tmp_path / "package.json"
    manifest.write_text(json.dumps({"name": "demo"}), encoding="utf-8")
    assert _inspect_typescript(tmp_path).status is ToolStatus.MISSING
    manifest.write_text(
        json.dumps({"devDependencies": {"@lunisticai/stackemic": f"^{__version__}"}}),
        encoding="utf-8",
    )
    assert _inspect_typescript(tmp_path).status is ToolStatus.MISSING


def test_web_status_rejects_malformed_or_contradictory_package_data(tmp_path: Path) -> None:
    manifest = tmp_path / "package.json"
    manifest.write_text(
        json.dumps({"dependencies": {"@lunisticai/stackemic": "file:local"}}), encoding="utf-8"
    )
    assert _inspect_typescript(tmp_path).status is ToolStatus.CONFLICTING
    manifest.write_text("{", encoding="utf-8")
    assert _inspect_typescript(tmp_path).status is ToolStatus.CONFLICTING


def test_web_merge_preserves_existing_dependency_sections(tmp_path: Path) -> None:
    manifest = tmp_path / "package.json"
    manifest.write_text(
        json.dumps(
            {
                "dependencies": {"@lunisticai/stackemic": f"^{__version__}"},
                "devDependencies": {"unrelated": "1.0.0"},
                "optionalDependencies": {"@lunisticai/stackemic-devtools": __version__},
            }
        ),
        encoding="utf-8",
    )
    _merge_web_package_json(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["dependencies"]["@lunisticai/stackemic"] == f"^{__version__}"
    assert data["optionalDependencies"]["@lunisticai/stackemic-devtools"] == __version__
    assert data["devDependencies"] == {"unrelated": "1.0.0"}


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_web_install_rejects_symlinked_node_modules_before_writes(tmp_path: Path, capsys) -> None:
    target = tmp_path / "project"
    target.mkdir()
    external = tmp_path / "external-node-modules"
    external.mkdir()
    (target / "node_modules").symlink_to(external, target_is_directory=True)

    assert main(["init", str(target), "--typescript", "--yes"]) == 1
    assert "Refusing to use symlinked web install path" in capsys.readouterr().err
    assert not (target / "package.json").exists()
    assert not (target / "app.py").exists()


def test_new_web_manifest_has_project_name_and_private_flag(tmp_path: Path) -> None:
    from stackemic.tooling.commands.init import _render_web_package_json

    data = json.loads(_render_web_package_json(tmp_path / "package.json", "demo"))
    assert data["name"] == "demo"
    assert data["private"] is True


def test_configured_web_project_skips_installs_when_node_modules_missing(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    target = tmp_path / "configured"
    target.mkdir()
    (target / "package.json").write_text(
        json.dumps(
            {
                "name": "configured",
                "devDependencies": {
                    "@lunisticai/stackemic": f"^{__version__}",
                    "@lunisticai/stackemic-devtools": f"^{__version__}",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("stackemic.tooling.commands.init._check_node_npm", lambda: None)
    calls = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kwargs: (
            calls.append(list(command)) or subprocess.CompletedProcess(command, 0)
        ),
    )
    assert main(["init", str(target), "--typescript", "--yes"]) == 0
    assert ["npm", "install"] not in calls
    assert "Skipped installs: the target directory existed before init." in capsys.readouterr().out


def test_configured_web_project_skips_installs_when_node_modules_are_outdated(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    target = tmp_path / "configured-old"
    target.mkdir()
    (target / "package.json").write_text(
        json.dumps(
            {
                "name": "configured-old",
                "devDependencies": {
                    "@lunisticai/stackemic": f"^{__version__}",
                    "@lunisticai/stackemic-devtools": f"^{__version__}",
                },
            }
        ),
        encoding="utf-8",
    )
    for package in ("@lunisticai/stackemic", "@lunisticai/stackemic-devtools"):
        package_manifest = target / "node_modules" / package / "package.json"
        package_manifest.parent.mkdir(parents=True, exist_ok=True)
        package_manifest.write_text(json.dumps({"version": "0.2.0"}), encoding="utf-8")
    monkeypatch.setattr("stackemic.tooling.commands.init._check_node_npm", lambda: None)
    calls = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kwargs: (
            calls.append(list(command)) or subprocess.CompletedProcess(command, 0)
        ),
    )
    assert main(["init", str(target), "--typescript", "--yes"]) == 0
    assert ["npm", "install"] not in calls
    assert "Skipped installs: the target directory existed before init." in capsys.readouterr().out


def test_web_readme_uses_separate_exact_commands(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("stackemic.tooling.commands.init._check_node_npm", lambda: None)
    target = tmp_path / "docs"
    assert main(["init", str(target), "--typescript", "--no-install", "--yes"]) == 0
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "- TypeScript client: yes" in readme
    assert "npm install" in readme
    assert "install them with `stackemic setup`" in readme
    assert "uv tool install" not in readme
    assert "npm exec stackemic-devtools" not in readme
    assert "npm run dev" not in readme
    assert "configure it in your editor" not in readme.split("```bash")[1].split("```")[0].lower()


def test_no_install_does_not_require_node_or_npm(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "stackemic.tooling.commands.init._check_node_npm",
        lambda: (_ for _ in ()).throw(AssertionError("runtime gate")),
    )
    assert main(["init", str(tmp_path / "web"), "--typescript", "--no-install", "--yes"]) == 0


def test_no_install_initial_web_project_needs_no_runtime(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path / "initial"), "--typescript", "--no-install", "--yes"]) == 0


def test_web_runtime_gate_reports_missing_and_unsupported_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _command: None)
    assert _check_node_npm() == "node is required for web tools. Install node 24.18 or newer."

    monkeypatch.setattr(shutil, "which", lambda command: f"/tools/{command}")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command,
            0,
            stdout="23.0.0\n" if command[0].endswith("node") else "11.5.1\n",
            stderr="",
        ),
    )
    assert _check_node_npm() == "Unsupported node 23.0.0. Require 24.18 <= node < 25."


def test_web_runtime_gate_fails_before_writes(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "unsupported-runtime"
    monkeypatch.setattr(
        "stackemic.tooling.commands.init._check_node_npm",
        lambda: "Unsupported node 23.0.0. Require 24.18 <= node < 25.",
    )

    assert main(["init", str(target), "--typescript", "--yes"]) == 1
    assert not target.exists()


def test_outdated_web_specs_need_approval_before_replacement(tmp_path: Path) -> None:
    target = tmp_path / "outdated-web"
    target.mkdir()
    manifest = target / "package.json"
    original = json.dumps(
        {
            "name": "demo",
            "devDependencies": {
                "@lunisticai/stackemic": "^0.2.0",
                "@lunisticai/stackemic-devtools": "^0.2.0",
            },
        }
    )
    manifest.write_text(original, encoding="utf-8")
    assert main(["init", str(target), "--typescript", "--no-install", "--yes"]) == 1
    assert manifest.read_text(encoding="utf-8") == original

    assert (
        main(
            [
                "init",
                str(target),
                "--typescript",
                "--upgrade-typescript",
                "--no-install",
                "--yes",
            ]
        )
        == 0
    )
    dependencies = json.loads(manifest.read_text(encoding="utf-8"))["devDependencies"]
    # The outdated TypeScript client is updated; init leaves other packages as they are.
    assert dependencies == {
        "@lunisticai/stackemic": RELEASE_LINE.replace(",", ".0 ") + ".0",
        "@lunisticai/stackemic-devtools": "^0.2.0",
    }


def test_web_init_merges_local_packages_without_python_tool_dependencies(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("stackemic.tooling.commands.init._check_node_npm", lambda: None)
    assert main(["init", str(tmp_path / "web"), "--typescript", "--no-install", "--yes"]) == 0
    target = tmp_path / "web"
    package = json.loads((target / "package.json").read_text(encoding="utf-8"))
    assert set(package["devDependencies"]) == {"@lunisticai/stackemic"}
    assert "@lunisticai" not in (target / "pyproject.toml").read_text(encoding="utf-8")
    assert "Node 24.18.x" in (target / "README.md").read_text(encoding="utf-8")


def test_web_dry_run_does_not_check_runtime_or_write_manifest(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "stackemic.tooling.commands.init._check_node_npm",
        lambda: (_ for _ in ()).throw(AssertionError("runtime check in dry run")),
    )
    target = tmp_path / "web-preview"
    assert main(["init", str(target), "--typescript", "--dry-run", "--yes"]) == 0
    assert not target.exists()


def test_init_skips_installs_in_an_existing_directory(tmp_path: Path, monkeypatch, capsys) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    calls: list[list[str]] = []

    def record(command, *, cwd, check):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", record)

    assert main(["init", str(target), "--package-manager", "pip", "--typescript", "--yes"]) == 0

    assert calls == []
    assert "Skipped installs: the target directory existed before init." in capsys.readouterr().out
    assert (target / "pyproject.toml").is_file()


def test_init_help_describes_the_src_layout(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["init", "--help"])

    assert stopped.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "one package under src/ that holds app.py, cli.py, and mcp.py" in text


def test_init_src_layout_puts_the_application_root_in_the_package(
    tmp_path: Path,
) -> None:
    target = tmp_path / "demo-api"

    exit_code = main(
        [
            "init",
            str(target),
            "--name",
            "demo-api",
            "--adapter",
            "fastapi",
            "--adapters",
            "cli",
            "fastmcp",
            "--layout",
            "src",
            "--no-install",
            "--yes",
        ]
    )

    assert exit_code == 0
    package = target / "src" / "demo_api"
    for name in ("access.py", "app.py", "cli.py", "mcp.py"):
        assert (package / name).is_file(), name
        assert not (target / name).exists(), f"{name} must not be in the project root"
    stack = package / "domains" / "items" / "stack.py"
    assert "class Item(Stack(BaseModel)):" in stack.read_text(encoding="utf-8")
    app = (package / "app.py").read_text(encoding="utf-8")
    assert "api = Stackemic(" in app
    assert "from demo_api.domains.items.stack import Item" in app
    assert "from demo_api.access import access" in app
    assert "class Item" not in app
    assert "from demo_api.app import api" in (package / "cli.py").read_text(encoding="utf-8")
    assert "from demo_api.app import api" in (package / "mcp.py").read_text(encoding="utf-8")
    assert "demo_api.app:api" in (target / "alembic.ini").read_text(encoding="utf-8") + (
        target / "migrations" / "env.py"
    ).read_text(encoding="utf-8")

    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "own processes, create `src/demo_api/workers.py`:" in readme
    assert "from demo_api.app import api\n\napi.workers.pool(" in readme
    assert not (package / "workers.py").exists()

    data = tomllib.loads((target / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["entry-points"]["stackemic.apps"] == {"demo-api": "demo_api.app:api"}
    assert data["project"]["entry-points"]["stackemic.adapter-applications"] == {
        "8-demo-api.cli": "demo_api.cli:cli",
        "8-demo-api.mcp": "demo_api.mcp:mcp",
    }
    assert data["tool"]["hatch"]["build"]["targets"]["wheel"] == {"packages": ["src/demo_api"]}


def test_init_src_layout_rejects_a_name_that_is_not_a_package(tmp_path: Path) -> None:
    target = tmp_path / "shop"

    exit_code = main(
        ["init", str(target), "--name", "1shop", "--layout", "src", "--no-install", "--yes"]
    )

    assert exit_code == 1
    assert not (target / "pyproject.toml").exists()


@pytest.mark.parametrize("manager", ["uv", "pip"])
def test_init_gives_each_command_with_the_project_environment(
    tmp_path: Path, capsys, manager: str
) -> None:
    """A bare ``alembic`` or ``shop-serve`` is not on the PATH of a new user."""

    target = tmp_path / "shop"
    arguments = ["--package-manager", manager, "--adapters", "cli", "fastmcp", "--no-install"]
    assert main(["init", str(target), *arguments, "--yes"]) == 0

    folder = "uv run " if manager == "uv" else str(Path(".venv/bin")) + os.sep
    if manager == "pip" and os.name == "nt":
        folder = str(Path(".venv/Scripts")) + os.sep
    readme = (target / "README.md").read_text(encoding="utf-8")
    printed = capsys.readouterr().out
    assert f"Run with: {folder}shop-serve\n" in printed
    assert f"first revision with: {folder}{INITIAL_REVISION_STEP}\n" in printed
    for command in (
        "shop-serve\n",
        "shop --help`",
        "shop-mcp`",
        "stackemic runtime stop shop`",
        INITIAL_REVISION_STEP,
        "alembic stamp heads",
        "alembic upgrade heads",
        "alembic check`",
    ):
        assert folder + command in readme
        assert readme.count(folder + "alembic") == readme.count("alembic")


def test_readme_names_the_mcp_setup_command(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    args = ["init", str(target), "--adapter", "starlette", "--adapters", "fastmcp"]
    assert main([*args, "--no-install", "--yes"]) == 0

    readme = (target / "README.md").read_text(encoding="utf-8")

    assert "stackemic mcp setup" in readme
    assert "STACKEMIC_APPLICATION_CONTEXT_FILE" not in readme
    assert "stackemic mcp setup" in (target / "mcp.py").read_text(encoding="utf-8")
