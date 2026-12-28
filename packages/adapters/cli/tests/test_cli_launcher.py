from __future__ import annotations

import json
import os
import subprocess
import sys
from io import BytesIO, TextIOWrapper
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from stackemic.adapters.cli.launcher import main
from stackemic.adapters.sdk import ApplicationInvocationContext


def _result(*, exit_code: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(exit_code=exit_code, stdout=stdout, stderr=stderr)


def _run_launcher_subprocess(
    *,
    stdout: str,
    argv: tuple[str, ...],
) -> subprocess.CompletedProcess[bytes]:
    script = f"""
from types import SimpleNamespace
import sys

import stackemic.adapters.cli.launcher as launcher


class Runtime:
    def ensure_running(self):
        return None

    def invoke_cli(self, argv, *, invocation_context):
        return SimpleNamespace(exit_code=0, stdout={stdout!r}, stderr="")


launcher.ApplicationRuntimeClient = lambda **kwargs: Runtime()
print(f"ENCODING={{sys.stdout.encoding}}", file=sys.stderr)
raise SystemExit(launcher.main(app_name="encoding-test", argv={list(argv)!r}))
"""
    environment = os.environ.copy()
    environment.pop("PYTHONUTF8", None)
    environment.pop("PYTHONIOENCODING", None)
    environment.pop("STACKEMIC_APPLICATION_CONTEXT_FILE", None)
    return subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", script],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )


def test_launcher_resolves_custom_script_name_from_installed_owner(monkeypatch) -> None:
    from stackemic.adapters.cli import launcher

    console = SimpleNamespace(
        group="console_scripts", name="storeroom", value="stackemic.adapters.cli.launcher:main"
    )
    app = SimpleNamespace(
        group="stackemic.apps",
        name="tracker",
        value="stackemic.runtime.application_service.file_exports:application",
    )
    other = SimpleNamespace(group="console_scripts", name="other", value="other:main")
    monkeypatch.setattr(launcher.sys, "argv", ["/bin/storeroom"])
    monkeypatch.setattr(
        launcher.metadata,
        "distributions",
        lambda: [SimpleNamespace(entry_points=(console, app, other))],
    )
    assert launcher._detect_app_name() == "tracker"
    other_app = SimpleNamespace(group="stackemic.apps", name="other-app", value=app.value)
    monkeypatch.setattr(
        launcher.metadata,
        "distributions",
        lambda: [SimpleNamespace(entry_points=(console, app, other_app))],
    )
    with pytest.raises(RuntimeError, match="multiple application owners"):
        launcher._detect_app_name()


def test_launcher_executes_through_application_runtime(capsys) -> None:
    recorded: list[tuple[list[str], ApplicationInvocationContext]] = []
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: (
            recorded.append((argv, invocation_context))
            or _result(
                exit_code=7,
                stdout=f"stdout:{' '.join(argv)}\n",
                stderr="warning\n",
            )
        ),
    )
    with patch(
        "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
        return_value=runtime,
    ) as client_cls:
        exit_code = main(app_name="myapp", argv=["serve", "--port", "8000"])

    client_cls.assert_called_once()
    assert client_cls.call_args.kwargs["app_name"] == "myapp"
    assert exit_code == 7
    captured = capsys.readouterr()
    assert captured.out == "stdout:serve --port 8000\n"
    assert captured.err == "warning\n"
    assert set(recorded[0][1].headers) == {"idempotency-key"}
    assert recorded[0][1].provenance == "installed-cli"


def test_launcher_selects_named_exported_application(capsys) -> None:
    recorded: list[tuple[list[str], str | None]] = []
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context, application=None: (
            recorded.append((argv, application)) or _result(stdout="selected\n")
        ),
    )
    with patch(
        "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
        return_value=runtime,
    ):
        exit_code = main(
            app_name="myapp",
            argv=["--application", "support", "status"],
        )

    assert exit_code == 0
    assert recorded == [(["status"], "support")]
    assert capsys.readouterr().out == "selected\n"


def test_launcher_safely_encodes_unicode_for_cp1252_stream() -> None:
    output = "┌─ Stackémic help ─┐\n│ --help │\n└────────┘\n"
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: _result(stdout=output),
    )
    raw_stdout = BytesIO()
    encoded_stdout = TextIOWrapper(
        raw_stdout,
        encoding="cp1252",
        errors="strict",
        newline="",
        write_through=True,
    )

    with (
        patch(
            "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
            return_value=runtime,
        ),
        patch("stackemic.adapters.cli.launcher.sys.stdout", encoded_stdout),
    ):
        assert main(app_name="myapp", argv=["--help"]) == 0

    assert raw_stdout.getvalue().decode("cp1252") == (
        "+- Stackémic help -+\n| --help |\n+--------+\n"
    )
    encoded_stdout.detach()


def test_launcher_preserves_exact_unicode_for_utf8_stream() -> None:
    output = "╭─ Stackémic 漢字 ─╮\n"
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: _result(stdout=output),
    )
    raw_stdout = BytesIO()
    encoded_stdout = TextIOWrapper(
        raw_stdout,
        encoding="utf-8",
        errors="strict",
        newline="",
        write_through=True,
    )

    with (
        patch(
            "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
            return_value=runtime,
        ),
        patch("stackemic.adapters.cli.launcher.sys.stdout", encoded_stdout),
    ):
        assert main(app_name="myapp", argv=["--help"]) == 0

    assert raw_stdout.getvalue() == output.encode("utf-8")
    encoded_stdout.detach()


def test_launcher_safely_encodes_runtime_error_for_cp1252_stderr() -> None:
    runtime = SimpleNamespace(
        ensure_running=lambda: (_ for _ in ()).throw(RuntimeError("╭─ unavailable ─╮")),
    )
    raw_stderr = BytesIO()
    encoded_stderr = TextIOWrapper(
        raw_stderr,
        encoding="cp1252",
        errors="strict",
        newline="",
        write_through=True,
    )

    with (
        patch(
            "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
            return_value=runtime,
        ),
        patch("stackemic.adapters.cli.launcher.sys.stderr", encoded_stderr),
    ):
        assert main(app_name="myapp", argv=["status"]) == 1

    assert raw_stderr.getvalue().decode("cp1252") == "Error: +- unavailable -+\n"
    encoded_stderr.detach()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console encoding regression")
def test_launcher_subprocess_handles_unicode_help_with_default_windows_cp1252() -> None:
    completed = _run_launcher_subprocess(
        stdout="┌─ Stackémic help ─┐\n│ --help │\n└────────┘\n",
        argv=("--help",),
    )
    stderr = completed.stderr.decode("cp1252", errors="replace")

    assert "encoding=cp1252" in stderr.lower()
    assert completed.returncode == 0, stderr
    assert completed.stdout.decode("cp1252") == (
        "+- Stackémic help -+\r\n| --help |\r\n+--------+\r\n"
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console encoding regression")
def test_launcher_subprocess_emits_json_with_default_windows_cp1252() -> None:
    payload = {"label": "Stackémic", "ok": True}
    completed = _run_launcher_subprocess(
        stdout=f"{json.dumps(payload)}\n",
        argv=("status", "--output", "json"),
    )
    stderr = completed.stderr.decode("cp1252", errors="replace")

    assert "encoding=cp1252" in stderr.lower()
    assert completed.returncode == 0, stderr
    assert json.loads(completed.stdout.decode("cp1252")) == payload


def test_launcher_never_resolves_or_constructs_app_locally() -> None:
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: _result(),
    )
    with (
        patch(
            "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
            return_value=runtime,
        ),
        patch(
            "stackemic.runtime.application_service.app_registry.resolve_app",
            side_effect=AssertionError("launcher constructed the app locally"),
        ),
    ):
        assert main(app_name="myapp", argv=["status"]) == 0


def test_launcher_detects_app_name_from_argv() -> None:
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: _result(),
    )
    with (
        patch(
            "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
            return_value=runtime,
        ) as client_cls,
        patch("stackemic.adapters.cli.launcher.sys.argv", ["/bin/myapp", "serve"]),
    ):
        assert main() == 0
    assert client_cls.call_args.kwargs["app_name"] == "myapp"


def test_launcher_accepts_app_override() -> None:
    recorded: list[list[str]] = []
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: recorded.append(argv) or _result(),
    )
    with patch(
        "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
        return_value=runtime,
    ) as client_cls:
        assert main(argv=["--app", "actual", "--", "serve", "--output", "json"]) == 0
    assert client_cls.call_args.kwargs["app_name"] == "actual"
    assert recorded == [["serve", "--output", "json"]]


def test_launcher_returns_1_when_app_override_missing(capsys) -> None:
    exit_code = main(argv=["--app"])

    assert exit_code == 1
    assert "--app requires a value" in capsys.readouterr().err


def test_launcher_reports_runtime_failure(capsys) -> None:
    runtime = SimpleNamespace(
        ensure_running=lambda: (_ for _ in ()).throw(RuntimeError("runtime unavailable")),
    )
    with patch(
        "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
        return_value=runtime,
    ):
        assert main(app_name="myapp", argv=["status"]) == 1
    assert "runtime unavailable" in capsys.readouterr().err


def test_launcher_defaults_app_name_to_app() -> None:
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: _result(),
    )
    with (
        patch(
            "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
            return_value=runtime,
        ) as client_cls,
        patch("stackemic.adapters.cli.launcher.sys.argv", [""]),
    ):
        assert main() == 0
    assert client_cls.call_args.kwargs["app_name"] == "app"


def test_launcher_reads_application_credentials_from_protected_context_file(
    tmp_path,
    monkeypatch,
) -> None:
    context_file = tmp_path / "application-context.json"
    context_file.write_text(
        json.dumps(
            {
                "headers": {"Authorization": "Bearer application-token"},
                "request_id": "installed-request-1",
            }
        ),
        encoding="utf-8",
    )
    context_file.chmod(0o600)
    monkeypatch.setenv("STACKEMIC_APPLICATION_CONTEXT_FILE", str(context_file))
    recorded: list[ApplicationInvocationContext] = []
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv, *, invocation_context: (
            recorded.append(invocation_context) or _result()
        ),
    )

    with patch(
        "stackemic.adapters.cli.launcher.ApplicationRuntimeClient",
        return_value=runtime,
    ):
        assert main(app_name="myapp", argv=["status"]) == 0

    [context] = recorded
    assert context.headers["authorization"] == "Bearer application-token"
    assert set(context.headers) == {"authorization", "idempotency-key"}
    assert context.request_id == "installed-request-1"
    assert context.provenance == "installed-cli"
