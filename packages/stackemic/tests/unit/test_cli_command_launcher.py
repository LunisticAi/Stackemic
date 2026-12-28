from __future__ import annotations

import json
import os
import subprocess
import sys
from argparse import Namespace
from io import BytesIO, TextIOWrapper

import pytest
from stackemic.runtime.application_service import CliInvocationResult
from stackemic.tooling.commands import cli
from stackemic.tooling.dispatch import dispatch
from stackemic.tooling.parser import build_parser


class _Runtime:
    instances: list["_Runtime"] = []
    result = CliInvocationResult(exit_code=0, stdout="", stderr="")
    commands: dict[str, object] = {"names": []}
    error: RuntimeError | None = None

    def __init__(self, *, app_name: str) -> None:
        self.app_name = app_name
        self.argv: list[str] | None = None
        self.ensure_calls = 0
        type(self).instances.append(self)

    def ensure_running(self) -> dict[str, object]:
        self.ensure_calls += 1
        if type(self).error is not None:
            raise type(self).error
        return {"app_name": self.app_name}

    def invoke_cli(self, argv: list[str]) -> CliInvocationResult:
        self.argv = list(argv)
        return type(self).result

    def cli_commands(self) -> dict[str, object]:
        return type(self).commands


def _install_runtime(monkeypatch) -> None:
    _Runtime.instances = []
    _Runtime.result = CliInvocationResult(exit_code=0, stdout="", stderr="")
    _Runtime.commands = {"names": []}
    _Runtime.error = None
    monkeypatch.setattr(cli, "ApplicationRuntimeClient", _Runtime)


def _run_tooling_cli_subprocess(
    *,
    stdout: str,
    command_args: tuple[str, ...],
) -> subprocess.CompletedProcess[bytes]:
    script = f"""
from argparse import Namespace
from types import SimpleNamespace
import sys

from stackemic.tooling.commands import cli


class Runtime:
    def __init__(self, *, app_name):
        self.app_name = app_name

    def ensure_running(self):
        return None

    def invoke_cli(self, argv):
        return SimpleNamespace(exit_code=0, stdout={stdout!r}, stderr="")


cli.ApplicationRuntimeClient = Runtime
print(f"ENCODING={{sys.stdout.encoding}}", file=sys.stderr)
raise SystemExit(
    cli.handle_cli(
        Namespace(
            cli_cmd="run",
            app_ref="encoding-test",
            command_args={command_args!r},
        )
    )
)
"""
    environment = os.environ.copy()
    environment.pop("PYTHONUTF8", None)
    environment.pop("PYTHONIOENCODING", None)
    return subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", script],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )


def test_cli_parser_exposes_run_and_commands_subcommands() -> None:
    parser = build_parser()

    run_args = parser.parse_args(["cli", "run", "demo", "--", "users", "list", "--output", "json"])
    assert run_args.command == "cli"
    assert run_args.cli_cmd == "run"
    assert run_args.app_ref == "demo"
    assert run_args.command_args == ["users", "list", "--output", "json"]

    commands_args = parser.parse_args(["cli", "commands", "demo", "--json"])
    assert commands_args.command == "cli"
    assert commands_args.cli_cmd == "commands"
    assert commands_args.app_ref == "demo"
    assert commands_args.json is True


def test_dispatch_routes_cli_command(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_handle_cli(args):
        captured["args"] = args
        return 17

    monkeypatch.setattr("stackemic.tooling.dispatch.cli.handle_cli", fake_handle_cli)
    args = Namespace(command="cli", cli_cmd="run")

    assert dispatch(args) == 17
    assert captured["args"] is args


def test_cli_run_uses_persistent_runtime_and_forwards_streams(monkeypatch, capsys) -> None:
    _install_runtime(monkeypatch)
    _Runtime.result = CliInvocationResult(
        exit_code=42,
        stdout="created\n",
        stderr="warning\n",
    )

    args = Namespace(
        cli_cmd="run",
        app_ref="demo",
        command_args=("--", "users", "list"),
    )
    assert cli.handle_cli(args) == 42

    runtime = _Runtime.instances[0]
    assert runtime.app_name == "demo"
    assert runtime.ensure_calls == 1
    assert runtime.argv == ["users", "list"]
    captured = capsys.readouterr()
    assert captured.out == "created\n"
    assert captured.err == "warning\n"


def test_cli_run_safely_encodes_unicode_for_cp1252_stream(monkeypatch) -> None:
    _install_runtime(monkeypatch)
    _Runtime.result = CliInvocationResult(
        exit_code=0,
        stdout="┌─ Workspace ─┐\n",
        stderr="",
    )
    raw_stdout = BytesIO()
    encoded_stdout = TextIOWrapper(
        raw_stdout,
        encoding="cp1252",
        errors="strict",
        newline="",
        write_through=True,
    )
    original_stdout = sys.stdout
    monkeypatch.setattr(sys, "stdout", encoded_stdout)
    try:
        assert (
            cli.handle_cli(
                Namespace(
                    cli_cmd="run",
                    app_ref="demo",
                    command_args=("runner", "workspaces", "--help"),
                )
            )
            == 0
        )
    finally:
        monkeypatch.setattr(sys, "stdout", original_stdout)

    assert raw_stdout.getvalue().decode("cp1252") == "+- Workspace -+\n"
    encoded_stdout.detach()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console encoding regression")
def test_cli_run_subprocess_handles_unicode_help_with_default_windows_cp1252() -> None:
    completed = _run_tooling_cli_subprocess(
        stdout="┌─ Workspace ─┐\n",
        command_args=("runner", "workspaces", "--help"),
    )
    stderr = completed.stderr.decode("cp1252", errors="replace")

    assert "encoding=cp1252" in stderr.lower()
    assert completed.returncode == 0, stderr
    assert completed.stdout.decode("cp1252") == "+- Workspace -+\r\n"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console encoding regression")
def test_cli_run_subprocess_emits_json_with_default_windows_cp1252() -> None:
    payload = {"workspace": "Café", "ok": True}
    completed = _run_tooling_cli_subprocess(
        stdout=f"{json.dumps(payload)}\n",
        command_args=("runner", "workspaces", "--output", "json"),
    )
    stderr = completed.stderr.decode("cp1252", errors="replace")

    assert "encoding=cp1252" in stderr.lower()
    assert completed.returncode == 0, stderr
    assert json.loads(completed.stdout.decode("cp1252")) == payload


def test_cli_run_passes_empty_argv(monkeypatch) -> None:
    _install_runtime(monkeypatch)

    args = Namespace(cli_cmd="run", app_ref="demo", command_args=())
    assert cli.handle_cli(args) == 0
    assert _Runtime.instances[0].argv == []


def test_cli_run_reports_runtime_error(monkeypatch, capsys) -> None:
    _install_runtime(monkeypatch)
    _Runtime.error = RuntimeError("No installed app")

    args = Namespace(cli_cmd="run", app_ref="missing", command_args=())
    assert cli.handle_cli(args) == 1
    assert "No installed app" in capsys.readouterr().err


def test_cli_commands_prints_runtime_metadata_as_json(monkeypatch, capsys) -> None:
    _install_runtime(monkeypatch)
    _Runtime.commands = {
        "names": [["user", "list"], ["user", "create"]],
        "commands": {},
    }

    args = Namespace(cli_cmd="commands", app_ref="demo", json=True)
    assert cli.handle_cli(args) == 0
    assert json.loads(capsys.readouterr().out) == _Runtime.commands
    assert _Runtime.instances[0].ensure_calls == 1


def test_cli_commands_prints_text_names(monkeypatch, capsys) -> None:
    _install_runtime(monkeypatch)
    _Runtime.commands = {"names": [["user", "list"], ["user", "create"]]}

    args = Namespace(cli_cmd="commands", app_ref="demo", json=False)
    assert cli.handle_cli(args) == 0
    assert capsys.readouterr().out == "user list\nuser create\n"


def test_cli_commands_falls_back_to_commands_key(monkeypatch, capsys) -> None:
    _install_runtime(monkeypatch)
    _Runtime.commands = {"commands": [["user", "list"]]}

    args = Namespace(cli_cmd="commands", app_ref="demo", json=False)
    assert cli.handle_cli(args) == 0
    assert capsys.readouterr().out == "user list\n"


def test_cli_commands_reports_runtime_error(monkeypatch, capsys) -> None:
    _install_runtime(monkeypatch)
    _Runtime.error = RuntimeError("Missing cli")

    args = Namespace(cli_cmd="commands", app_ref="demo", json=False)
    assert cli.handle_cli(args) == 1
    assert "Missing cli" in capsys.readouterr().err


def test_handle_cli_rejects_unknown_subcommand(capsys) -> None:
    args = Namespace(cli_cmd="unknown")
    assert cli.handle_cli(args) == 1
    assert "Unknown cli subcommand" in capsys.readouterr().out
