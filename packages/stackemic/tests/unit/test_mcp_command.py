"""``stackemic mcp setup | remove | config | serve``: parser, output, and exit codes."""

from __future__ import annotations

import json
import tomllib
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service import environment_file
from stackemic.tooling import agents, app_mcp
from stackemic.tooling.commands import mcp
from stackemic.tooling.dispatch import dispatch
from stackemic.tooling.parser import build_parser
from stackemic.tooling.toolbox import management, mcp_credentials

from tools.test_runtime_isolation import use_account_runtime_root


def test_mcp_parser_exposes_the_commands() -> None:
    parser = build_parser()
    serve = parser.parse_args(["mcp", "serve", "shop", "--server", "client"])
    setup = parser.parse_args(["mcp", "setup"])
    remove = parser.parse_args(["mcp", "remove", "shop", "--yes"])
    config = parser.parse_args(["mcp", "config", "shop", "--host", "codex"])

    assert (serve.mcp_cmd, serve.app_ref, serve.server, serve.transport) == (
        "serve",
        "shop",
        "client",
        "stdio",
    )
    assert (setup.mcp_cmd, setup.app_ref, setup.agents) == ("setup", None, None)
    assert (remove.mcp_cmd, remove.app_ref, remove.yes) == ("remove", "shop", True)
    assert (config.mcp_cmd, config.app_ref, config.host, config.url) == (
        "config",
        "shop",
        "codex",
        None,
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["mcp", "config", "shop"],
        ["mcp", "config", "shop", "--host", "vim"],
        ["mcp", "config", "shop", "--host", "codex", "--base-url", "https://x.test"],
        ["mcp", "config", "shop", "--host", "codex", "--transport", "stdio"],
        ["mcp", "setup", "--agents", "vim"],
        ["mcp", "setup", "--environment-file", "a.env", "--no-environment-file"],
        ["mcp", "serve", "shop", "--server", "client", "--service-home", "/tmp"],
    ],
    ids=" ".join,
)
def test_wrong_and_removed_options_are_rejected(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        build_parser().parse_args(argv)

    assert refused.value.code == 2


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """The installed app ``shop`` with one closed server, and Codex and Cursor in a sandbox."""
    home = tmp_path / "home"
    for folder in (".codex", ".cursor"):
        (home / folder).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name, folder in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_STATE_HOME", ".local/state"),
        ("XDG_CACHE_HOME", ".cache"),
    ):
        monkeypatch.setenv(name, str(home / folder))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(
        "setmyvibe.integrations.processes.Processes.running", lambda self, name: False
    )
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")
    monkeypatch.setattr(environment_file, "environment_root", lambda: tmp_path / "environments")
    monkeypatch.setattr(management, "installed_applications", lambda interface=None: ("shop",))
    monkeypatch.chdir(tmp_path)

    calls: list[str] = []
    failures: dict[str, str] = {}
    server: dict[str, Any] = {
        "server": "support",
        "auth": "application-context",
        "command": "/tools/bin/shop-mcp",
        "args": ["--app", "shop", "--server", "support"],
        "env": {},
        "http_path": "/mcp/support",
        "credential_file": "/private/support.json",
        "credential_ready": False,
        "credential_expires": None,
        "credential_days": 365,
    }

    state: dict[str, Any] = {
        "app": "shop",
        "development": False,
        "environment_file": None,
        "login_service": False,
        "running": False,
        "servers": [server],
    }

    def run_app(target: Any, operation: str, args: list[str]) -> CompletedProcess[str]:
        calls.append(operation)
        if operation in failures:
            return CompletedProcess([], 1, "", f"Toolbox error: {failures[operation]}\n")
        return CompletedProcess([], 0, json.dumps(state if operation == "entries" else {}), "")

    monkeypatch.setattr(app_mcp, "run_app", run_app)

    def codex() -> dict[str, Any]:
        path = home / ".codex" / "config.toml"
        return tomllib.loads(path.read_text()).get("mcp_servers", {}) if path.exists() else {}

    return SimpleNamespace(calls=calls, failures=failures, server=server, state=state, codex=codex)


def _run(*argv: str) -> int:
    return dispatch(build_parser().parse_args(["mcp", *argv]))


def test_setup_with_yes_writes_the_entries(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("setup", "shop", "--agents", "codex", "--yes") == 0

    output = capsys.readouterr().out
    assert "shop-support" in app.codex()
    assert "support   create   acts as the only active user, valid for 365 days" in output
    assert "Next: Restart Codex." in output
    assert app.calls == ["entries", "credential"]


def test_setup_dry_run_writes_nothing(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("setup", "shop", "--agents", "codex", "--dry-run") == 0

    assert "create" in capsys.readouterr().out
    assert app.codex() == {} and app.calls == ["entries"]


def test_setup_json_prints_one_object_without_a_secret(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("setup", "shop", "--agents", "codex", "--yes", "--json") == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] is None and payload["exit_code"] == 0
    assert payload["apps"][0]["credentials"] == [{"server": "support", "action": "create"}]
    assert payload["apps"][0]["agents"]["results"][0]["action"] == "create"


def test_setup_without_yes_and_without_a_terminal_is_refused(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("setup", "shop", "--agents", "codex") == 2

    assert "--yes" in capsys.readouterr().err
    assert app.codex() == {}


def test_setup_of_an_unknown_app_exits_2(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("setup", "blog", "--yes", "--json") == 2

    assert "shop" in json.loads(capsys.readouterr().out)["error"]


def test_a_failed_credential_exits_1_and_changes_no_agent(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    app.failures["credential"] = "The application has no active user."

    assert _run("setup", "shop", "--agents", "codex", "--yes") == 1

    assert "no active user" in capsys.readouterr().err
    assert app.codex() == {}


@pytest.mark.parametrize(
    ("answers", "code", "written"),
    [
        (["codex", "", "y"], 0, True),
        (["codex", "", "n"], 2, False),
        # Back from the plan returns to the account, then to the agents; answers stay.
        (["codex", "ada", "b", "<", "", "", "y"], 0, True),
    ],
)
def test_the_questions_come_before_the_plan(
    app: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answers: list[str],
    code: int,
    written: bool,
) -> None:
    pending = list(answers)
    prompts: list[str] = []
    monkeypatch.setattr(mcp, "prompt_blocker", lambda **kwargs: None)
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)

    def answer(prompt: str = "") -> str:
        prompts.append(prompt)
        return pending.pop(0)

    monkeypatch.setattr("builtins.input", answer)

    assert _run("setup", "shop") == code

    assert pending == []
    assert ("shop-support" in app.codex()) is written
    captured = capsys.readouterr()
    assert "Step 1 of 4: Agents" in captured.out and "Step 3 of 4: Plan" in captured.out
    assert ("MCP setup cancelled. Nothing was changed." in captured.err) is not written
    if written:
        assert prompts[-1].startswith("Set up? [Y]es, [b]ack")
    if "ada" in answers:
        assert "acts as ada" in captured.out


def test_no_account_step_when_no_credential_is_needed(
    app: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app.server.update(auth="public", credential_ready=True)
    pending = ["y"]
    monkeypatch.setattr(mcp, "prompt_blocker", lambda **kwargs: None)
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    monkeypatch.setattr("builtins.input", lambda prompt="": pending.pop(0))

    assert _run("setup", "shop", "--agents", "codex") == 0

    assert "Step 1 of 2: Plan" in capsys.readouterr().out


def test_remove_takes_the_entries(app: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run("setup", "shop", "--agents", "codex", "--yes") == 0

    assert _run("remove", "shop", "--yes") == 0

    assert app.codex() == {}
    capsys.readouterr()
    assert _run("remove", "shop", "--yes") == 0
    assert app_mcp.NOTHING_TO_CHANGE in capsys.readouterr().out


@pytest.mark.parametrize("failed", [False, True])
def test_remove_json_says_that_a_copy_of_the_token_still_works(
    app: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    assert _run("setup", "shop", "--agents", "codex", "--yes") == 0
    credential = mcp_credentials.credential_file("stackemic-app-shop", "shop", "support")
    mcp_credentials.write_credential(credential, {"authorization": "Bearer x"})
    if failed:
        refused = agents.AgentResult((), (), error="boom")
        monkeypatch.setattr(app_mcp, "apply_removal", lambda target: refused)
    capsys.readouterr()

    assert _run("remove", "shop", "--yes", "--json") == int(failed)

    notes = json.loads(capsys.readouterr().out)["notes"]
    assert notes == ([] if failed else [app_mcp.removed_credential_text(None)])


def test_config_prints_the_entries_and_warns_without_a_credential(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("config", "shop", "--host", "claude") == 0

    captured = capsys.readouterr()
    entry = json.loads(captured.out)["mcpServers"]["shop-support"]
    assert entry["command"] == "/tools/bin/shop-mcp"
    assert "stackemic mcp setup shop" in captured.err


def test_config_with_url_prints_http_entries(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("config", "shop", "--host", "cursor", "--url", "https://api.example.test") == 0

    captured = capsys.readouterr()
    entry = json.loads(captured.out)["mcpServers"]["shop-support"]
    assert entry["url"] == "https://api.example.test/mcp/support"
    assert captured.err == ""


def test_dispatch_routes_mcp_command(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        "stackemic.tooling.dispatch.mcp.handle_mcp",
        lambda args: captured.setdefault("args", args) and 17,
    )
    args = Namespace(command="mcp", mcp_cmd="config")
    assert dispatch(args) == 17
    assert captured["args"] is args


def test_mcp_serve_delegates_to_persistent_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[list[str]] = []
    monkeypatch.setattr(
        "stackemic.adapters.fastmcp.launcher.main",
        lambda argv: recorded.append(argv) or 0,
    )
    args = Namespace(
        mcp_cmd="serve",
        app_ref="shop",
        server="client",
        transport="stdio",
    )
    assert mcp.handle_mcp(args) == 0
    assert recorded == [["--app", "shop", "--server", "client"]]


def test_mcp_rejects_non_stdio_serve(capsys: pytest.CaptureFixture[str]) -> None:
    serve = Namespace(mcp_cmd="serve", app_ref="shop", server="client", transport="sse")

    assert mcp.handle_mcp(serve) == 1
    assert "only supports --transport stdio" in capsys.readouterr().out


def test_messages_print_in_order_and_on_the_right_stream(
    app: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app.server.update(
        credential_ready=True,
        credential_expires=(datetime.now(UTC) + timedelta(days=3)).isoformat(),
    )
    assert _run("setup", "shop", "--agents", "codex", "--dry-run") == 0
    captured = capsys.readouterr()
    assert "Warning: The credential of shop-support expires on" in captured.err
    assert "expires on" not in captured.out

    assert _run("setup", "shop", "--agents", "codex", "--dry-run", "--json") == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["warnings"] and "Warning:" in captured.err

    seen: list[str] = []

    def answer(prompt: str = "") -> str:
        seen.append(capsys.readouterr().err)
        return "y"

    monkeypatch.setattr(mcp, "prompt_blocker", lambda **kwargs: None)
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    monkeypatch.setattr("builtins.input", answer)
    assert _run("setup", "shop", "--agents", "codex") == 0
    assert len(seen) == 1 and "Warning:" in seen[0]
    assert "Next: Restart Codex." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "code", "text"),
    [
        (["setup", "--yes"], 2, "stackemic mcp setup APP"),
        (["setup", "blog", "--yes"], 2, "stackemic tool mcp install ."),
        (["setup", "shop", "--yes", "--url", "https://x.test", "--renew"], 2, "own users"),
        (
            ["setup", "shop", "--agents", "codex", "--yes", "--environment-file", "missing.env"],
            2,
            "missing.env",
        ),
        (["config", "shop", "--host", "claude", "--url", "x.test"], 2, "http://"),
    ],
    ids=["no-target", "unknown-app", "url-option", "environment-file", "wrong-url"],
)
def test_input_errors_exit_2(
    app: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    code: int,
    text: str,
) -> None:
    assert _run(*argv) == code

    assert text in capsys.readouterr().err
    assert app.codex() == {}


def test_the_default_agents_are_the_installed_ones(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = [
        agents.Agent(host, host, installed, True, None, (), None)
        for host, installed in (("codex", True), ("cursor", False))
    ]
    monkeypatch.setattr(agents, "detect_agents", lambda: tuple(found))

    assert _run("setup", "shop", "--yes") == 0

    assert agents.owned_hosts("stackemic-app-shop") == ("codex",)


def test_the_environment_file_is_set_and_forgotten(
    app: SimpleNamespace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "shop.env"
    file.write_text("SHOP_KEY=FAKE-SECRET\n")
    file.chmod(0o600)

    assert (
        _run(
            "setup",
            "shop",
            "--agents",
            "codex",
            "--yes",
            "--environment-file",
            "shop.env",
            "--json",
        )
        == 0
    )
    output = capsys.readouterr().out
    assert json.loads(output)["apps"][0]["environment_file"] == str(file)
    assert "FAKE-SECRET" not in output and "environment" in app.calls

    app.state["environment_file"] = str(file)
    app.calls.clear()
    assert (
        _run("setup", "shop", "--agents", "codex", "--yes", "--no-environment-file", "--json") == 0
    )
    assert json.loads(capsys.readouterr().out)["apps"][0]["environment_file"] is None
    assert "environment" in app.calls


def test_config_for_codex_prints_toml(
    app: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    app.server["credential_ready"] = True

    assert _run("config", "shop", "--host", "codex") == 0

    captured = capsys.readouterr()
    assert tomllib.loads(captured.out)["mcp_servers"]["shop-support"]["args"][0] == "--app"
    assert captured.err == ""
