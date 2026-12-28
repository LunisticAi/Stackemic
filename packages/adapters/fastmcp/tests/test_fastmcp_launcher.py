from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import httpx2
import pytest
from stackemic.adapters.fastmcp import launcher
from stackemic.adapters.fastmcp.launcher import main
from stackemic.adapters.fastmcp.toolbox import _private_runtime_http_client


@pytest.fixture
def relay(tmp_path: Path) -> Path:
    path = tmp_path / "stackemic-fastmcp"
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    return path


def _launch(argv: list[str], relay: Path) -> list[list[str]]:
    commands: list[list[str]] = []

    def record(command: list[str]) -> int:
        commands.append(command)
        return 0

    with (
        patch.object(launcher, "relay_executable", return_value=relay),
        patch.object(launcher, "_exec_relay", side_effect=record),
    ):
        assert main(argv) == 0
    return commands


def _relay_command(relay: Path) -> list[str]:
    launcher_path = os.path.abspath(sys.argv[0])
    return [
        str(relay),
        *("--app", "myapp", "--python", sys.executable, "--launcher", launcher_path),
    ]


def test_toolbox_private_http_client_ignores_redirects_and_environment_proxies() -> None:
    with patch("httpx2.AsyncClient") as client_cls:
        _private_runtime_http_client(
            headers={"X-Stackemic-Runtime-Token": "secret"},
            follow_redirects=True,
        )

    client_cls.assert_called_once_with(
        headers={"X-Stackemic-Runtime-Token": "secret"},
        follow_redirects=False,
        timeout=httpx2.Timeout(30.0, read=300.0),
        trust_env=False,
    )


def test_toolbox_private_http_client_preserves_session_timeout() -> None:
    timeout = httpx2.Timeout(30.0, read=3600.0)
    with patch("httpx2.AsyncClient") as client_cls:
        _private_runtime_http_client(timeout=timeout)

    client_cls.assert_called_once_with(
        follow_redirects=False,
        timeout=timeout,
        trust_env=False,
    )


def test_launcher_hands_off_to_relay_with_app_server_and_python(relay: Path) -> None:
    commands = _launch(["--app", "myapp", "--server", "users"], relay)

    assert commands == [[*_relay_command(relay), "--server", "users"]]


def test_launcher_omits_server_when_none_is_selected(relay: Path) -> None:
    commands = _launch(["--app", "myapp"], relay)

    assert commands == [_relay_command(relay)]


def test_launcher_infers_app_name_from_script(relay: Path, monkeypatch) -> None:
    monkeypatch.setattr("stackemic.adapters.fastmcp.launcher.sys.argv", ["/bin/shop-mcp"])

    commands = _launch([], relay)

    assert commands[0][:3] == [str(relay), "--app", "shop"]


def test_launcher_reports_missing_relay(tmp_path: Path, capsys) -> None:
    with (
        patch.object(launcher, "relay_executable", return_value=tmp_path / "missing"),
        patch.object(launcher, "_exec_relay") as exec_relay,
    ):
        assert main(["--app", "myapp"]) == 1

    exec_relay.assert_not_called()
    assert capsys.readouterr().err.startswith("Error: The native MCP relay")


def test_launcher_passes_no_credentials_in_argv(relay: Path, tmp_path: Path, monkeypatch) -> None:
    context = tmp_path / "context.json"
    context.write_text('{"headers": {"authorization": "Bearer app-secret"}}', encoding="utf-8")
    context.chmod(0o600)
    monkeypatch.setenv("STACKEMIC_APPLICATION_CONTEXT_FILE", str(context))

    commands = _launch(["--app", "myapp"], relay)

    assert "app-secret" not in " ".join(commands[0])
    assert str(context) not in commands[0]


def test_relay_executable_is_the_stackemic_fastmcp_script() -> None:
    expected = "stackemic-fastmcp.exe" if os.name == "nt" else "stackemic-fastmcp"
    assert launcher.relay_executable().name == expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX replaces the process")
def test_exec_relay_replaces_process_on_posix() -> None:
    command = ["/env/bin/stackemic-fastmcp", "--app", "myapp"]
    order: list[str] = []
    with (
        patch.object(launcher.sys.stdout, "flush", side_effect=lambda: order.append("flush")),
        patch("os.execv", side_effect=lambda *_args: order.append("execv")) as execv,
        pytest.raises(AssertionError, match="os.execv returned"),
    ):
        launcher._exec_relay(command)

    execv.assert_called_once_with(command[0], command)
    assert order == ["flush", "execv"]


def test_exec_relay_waits_for_child_on_windows() -> None:
    command = ["C:/env/Scripts/stackemic-fastmcp.exe", "--app", "myapp"]
    with (
        patch.object(launcher.os, "name", "nt"),
        patch("subprocess.run") as run,
    ):
        run.return_value.returncode = 3
        assert launcher._exec_relay(command) == 3

    run.assert_called_once_with(command, check=False)
