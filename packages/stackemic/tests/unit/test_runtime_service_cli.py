"""`stackemic runtime service` command surface."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service.supervision import SupervisorError, SupervisorStart
from stackemic.tooling.commands import runtime as runtime_command
from stackemic.tooling.dispatch import dispatch
from stackemic.tooling.parser import build_parser


def _default_location() -> dict[str, object]:
    """The profile and runtime home that every runtime receipt of ``users.api`` names."""
    from stackemic.runtime.application_service import paths

    return {
        "profile": None,
        "runtime_home": str(paths.profile_runtime_home("users.api", None)),
    }


def test_parser_exposes_service_install_with_defaults() -> None:
    args = build_parser().parse_args(["runtime", "service", "install", "users.api"])

    assert args.command == "runtime"
    assert args.runtime_cmd == "service"
    assert args.service_cmd == "install"
    assert args.application == "users.api"
    assert args.environment_file is None
    assert args.starts_at == "login"
    assert args.timeout == 60.0


def test_parser_accepts_service_install_options() -> None:
    args = build_parser().parse_args(
        [
            "runtime",
            "service",
            "install",
            "users.api",
            "--environment-file",
            "/srv/users/runtime.env",
            "--starts-at",
            "boot",
            "--timeout",
            "90",
        ]
    )

    assert args.environment_file == Path("/srv/users/runtime.env")
    assert args.starts_at == "boot"
    assert args.timeout == 90.0


def test_parser_rejects_an_unknown_start_mode() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["runtime", "service", "install", "users.api", "--starts-at", "reboot"]
        )


def test_parser_exposes_service_uninstall_and_status() -> None:
    uninstall = build_parser().parse_args(["runtime", "service", "uninstall", "users.api"])
    status = build_parser().parse_args(["runtime", "service", "status", "users.api"])

    assert (uninstall.service_cmd, uninstall.application, uninstall.timeout) == (
        "uninstall",
        "users.api",
        30.0,
    )
    assert (status.service_cmd, status.application) == ("status", "users.api")
    assert not hasattr(status, "timeout")


def test_parser_requires_a_service_operation() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["runtime", "service", "users.api"])


def _dispatch(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = dispatch(build_parser().parse_args(argv))
    return code, json.loads(capsys.readouterr().out)


def test_service_install_emits_supervisor_receipt(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, Path | None, SupervisorStart, float]] = []

    def install(
        app_name: str,
        *,
        environment_file: Path | None,
        starts_at: SupervisorStart,
        timeout_seconds: float,
    ):
        calls.append((app_name, environment_file, starts_at, timeout_seconds))
        return {"operation": "runtime.service.install", "outcome": "installed"}

    monkeypatch.setattr(runtime_command, "install_supervisor", install)

    code, receipt = _dispatch(
        [
            "runtime",
            "service",
            "install",
            "users.api",
            "--environment-file",
            "/e.env",
            "--starts-at",
            "boot",
        ],
        capsys,
    )

    assert code == 0
    assert calls == [("users.api", Path("/e.env"), SupervisorStart.BOOT, 60.0)]
    assert receipt == {
        "operation": "runtime.service.install",
        "outcome": "installed",
        **_default_location(),
    }


def test_service_uninstall_and_status_emit_receipts(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runtime_command,
        "uninstall_supervisor",
        lambda app_name, *, timeout_seconds: {"app": app_name, "timeout": timeout_seconds},
    )
    monkeypatch.setattr(
        runtime_command, "supervisor_status", lambda app_name: {"observed": app_name}
    )

    assert _dispatch(["runtime", "service", "uninstall", "users.api"], capsys) == (
        0,
        {"app": "users.api", "timeout": 30.0, **_default_location()},
    )
    assert _dispatch(["runtime", "service", "status", "users.api"], capsys) == (
        0,
        {"observed": "users.api", **_default_location()},
    )


def test_service_errors_emit_structured_failure_receipts(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_app_name: str, **_kwargs: Any) -> dict[str, Any]:
        raise SupervisorError(
            "application_runtime_supervisor_unsupported",
            "No login/boot supervisor is supported on this platform.",
            evidence={"platform": "freebsd14"},
        )

    monkeypatch.setattr(runtime_command, "install_supervisor", refuse)

    code, receipt = _dispatch(["runtime", "service", "install", "users.api"], capsys)

    assert code == 2
    assert receipt == {
        "application": "users.api",
        "code": "application_runtime_supervisor_unsupported",
        "error": {
            "message": "No login/boot supervisor is supported on this platform.",
            "type": "SupervisorError",
        },
        "evidence": {"platform": "freebsd14"},
        "format_version": 1,
        "operation": "runtime.service.install",
        "outcome": "failed",
        "status": "failed",
        **_default_location(),
    }


@pytest.mark.parametrize("operation", ["install", "uninstall"])
def test_service_rejects_zero_timeout(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    monkeypatch.setattr(
        runtime_command,
        f"{operation}_supervisor",
        lambda *_args, **_kwargs: pytest.fail("timeout must be rejected first"),
    )

    code, receipt = _dispatch(
        ["runtime", "service", operation, "users.api", "--timeout", "0"], capsys
    )

    assert code == 2
    assert receipt["code"] == "application_runtime_timeout_invalid"
    assert receipt["operation"] == f"runtime.service.{operation}"
