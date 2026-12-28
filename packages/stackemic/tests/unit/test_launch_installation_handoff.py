"""A launcher of another installation uses the installation that runs the shared runtime.

Installations of one app (different environment prefixes) share one runtime home. A
launcher whose own installation cannot replace the running runtime hands its command to
the Stackemic CLI of the running installation instead of failing with an identity
conflict.
"""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.application_service import handoff
from stackemic.runtime.application_service.client import ApplicationRuntimeError
from stackemic.runtime.application_service.identity import APPLICATION_RUNTIME_API_VERSION
from stackemic.tooling.commands import launch


def _install(tmp_path: Path, name: str, *, cli: bool = True) -> Path:
    prefix = tmp_path / "installs" / name
    (prefix / "bin").mkdir(parents=True)
    if cli:
        (prefix / "bin" / "stackemic").write_text("#!/bin/sh\n")
    return prefix


def _identity(prefix: Path, *, version: str = "1.0.0") -> dict[str, Any]:
    return {
        "api_version": APPLICATION_RUNTIME_API_VERSION,
        "app_name": "shop",
        "stackemic_version": "1.0.0",
        "entry_point": "shop.app:create_app",
        "distribution": "shop",
        "distribution_version": version,
        "artifact_identity": f"digest-{prefix.name}",
        "installed_migration_identity": "migrations-one",
        "execution_identity": {
            "implementation": "cpython",
            "interpreter": str(prefix / "bin" / "python"),
            "prefix": str(prefix),
            "python_version": "3.14.0",
        },
    }


class _Observer:
    def __init__(self, readiness: dict[str, Any] | None | Exception) -> None:
        self.readiness = readiness

    def probe_readiness(self, *, timeout_seconds: float | None = None) -> dict[str, Any] | None:
        if isinstance(self.readiness, Exception):
            raise self.readiness
        return self.readiness


def _host(
    monkeypatch: pytest.MonkeyPatch,
    *,
    local: Path,
    running: dict[str, Any] | None | Exception,
    local_version: str = "1.0.0",
) -> list[str]:
    """This process runs from ``local``; ``running`` is what the runtime home reports."""

    identity_reads: list[str] = []

    def local_identity(app_name: str) -> dict[str, Any]:
        identity_reads.append(app_name)
        return _identity(local, version=local_version)

    readiness = (
        {"status": "ready", "runtime_id": "runtime-1", "runtime_identity": running}
        if isinstance(running, dict)
        else running
    )
    monkeypatch.setattr(
        handoff.ApplicationRuntimeClient,
        "for_observation",
        classmethod(lambda cls, **_kwargs: _Observer(readiness)),
    )
    monkeypatch.setattr(handoff, "application_runtime_identity", local_identity)
    monkeypatch.setattr(handoff, "execution_identity", lambda: {"prefix": str(local)})
    return identity_reads


def test_launcher_of_another_installation_hands_off_to_the_running_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _install(tmp_path, "installed")
    _host(monkeypatch, local=_install(tmp_path, "checkout"), running=_identity(installed))

    target = handoff.running_installation_handoff("shop")

    assert target is not None
    assert target.cli == installed / "bin" / "stackemic"
    assert target.running_prefix == str(installed)
    assert target.local_prefix == str(tmp_path / "installs" / "checkout")


def test_launcher_of_the_running_installation_does_not_hash_its_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = _install(tmp_path, "installed")
    reads = _host(monkeypatch, local=local, running=_identity(local))

    assert handoff.running_installation_handoff("shop") is None
    assert reads == []


def test_newer_installation_replaces_the_running_runtime_instead_of_handing_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _install(tmp_path, "installed")
    _host(
        monkeypatch,
        local=_install(tmp_path, "upgrade"),
        running=_identity(installed, version="1.0.0"),
        local_version="2.0.0",
    )

    assert handoff.running_installation_handoff("shop") is None


def test_older_installation_does_not_hand_off_and_keeps_its_downgrade_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _install(tmp_path, "installed")
    _host(
        monkeypatch,
        local=_install(tmp_path, "old"),
        running=_identity(installed, version="2.0.0"),
        local_version="1.0.0",
    )

    assert handoff.running_installation_handoff("shop") is None


def test_runtime_of_a_removed_installation_is_not_a_handoff_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    removed = tmp_path / "installs" / "removed"
    _host(monkeypatch, local=_install(tmp_path, "checkout"), running=_identity(removed))

    assert handoff.running_installation_handoff("shop") is None


def test_running_installation_without_a_stackemic_cli_is_not_a_handoff_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _install(tmp_path, "installed", cli=False)
    _host(monkeypatch, local=_install(tmp_path, "checkout"), running=_identity(installed))

    assert handoff.running_installation_handoff("shop") is None


@pytest.mark.parametrize(
    "running",
    [None, ApplicationRuntimeError("Application runtime is stopping.")],
    ids=["no-runtime", "unobservable-runtime"],
)
def test_no_observable_runtime_keeps_the_local_launcher(
    running: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _host(monkeypatch, local=_install(tmp_path, "checkout"), running=running)

    assert handoff.running_installation_handoff("shop") is None


def test_runtime_without_an_identity_keeps_the_local_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _host(monkeypatch, local=_install(tmp_path, "checkout"), running=None)
    monkeypatch.setattr(
        handoff.ApplicationRuntimeClient,
        "for_observation",
        classmethod(lambda cls, **_kwargs: _Observer({"status": "starting"})),
    )

    assert handoff.running_installation_handoff("shop") is None


def test_installation_cli_follows_the_platform_layout(tmp_path: Path) -> None:
    assert handoff.installation_cli(tmp_path, windows=False) == tmp_path / "bin" / "stackemic"
    assert (
        handoff.installation_cli(tmp_path, windows=True) == tmp_path / "Scripts" / "stackemic.exe"
    )


def test_posix_handoff_replaces_the_launcher_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(handoff.os, "execv", lambda path, argv: calls.append((path, argv)))
    monkeypatch.setattr(handoff, "_WINDOWS", False)
    cli = tmp_path / "bin" / "stackemic"

    handoff.run_handoff(cli, ["launch", "shop", "asgi"])

    assert calls == [(str(cli), [str(cli), "launch", "shop", "asgi"])]


def test_windows_handoff_runs_the_cli_bound_to_this_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(handoff, "_WINDOWS", True)
    monkeypatch.setattr(handoff, "run_bound", lambda argv: calls.append(argv) or 7)
    cli = tmp_path / "Scripts" / "stackemic.exe"

    assert handoff.run_handoff(cli, ["launch", "shop", "mcp"]) == 7
    assert calls == [[str(cli), "launch", "shop", "mcp"]]


@pytest.mark.parametrize(
    ("args", "argv"),
    [
        (
            Namespace(app="shop", surface="asgi", host="127.0.0.1", port=5123),
            ["launch", "shop", "asgi", "--host", "127.0.0.1", "--port", "5123"],
        ),
        (
            Namespace(app="shop", surface="mcp", server="admin"),
            ["launch", "shop", "mcp", "--server", "admin"],
        ),
        (Namespace(app="shop", surface="mcp"), ["launch", "shop", "mcp"]),
        (
            Namespace(app="shop", surface="cli", command_args=["--", "users", "list"]),
            ["launch", "shop", "cli", "--", "users", "list"],
        ),
        (
            Namespace(app="shop", surface="cli", command_args=("users", "list")),
            ["launch", "shop", "cli", "--", "users", "list"],
        ),
    ],
    ids=["asgi", "mcp-server", "mcp", "cli-separator", "cli"],
)
def test_handle_launch_hands_each_surface_to_the_running_installation(
    args: Namespace,
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    installed = _install(tmp_path, "installed")
    _host(monkeypatch, local=_install(tmp_path, "checkout"), running=_identity(installed))
    calls: list[tuple[Path, list[str]]] = []
    monkeypatch.setattr(handoff, "run_handoff", lambda cli, argv: calls.append((cli, argv)) or 0)
    monkeypatch.setattr(
        "stackemic.adapters.asgi.launcher.resolve_and_serve",
        lambda *_args, **_kwargs: pytest.fail("the local launcher must not run"),
    )

    assert launch.handle_launch(args) == 0

    assert calls == [(installed / "bin" / "stackemic", argv)]
    warning = capsys.readouterr().err
    assert "Another installation of app 'shop' runs the shared runtime" in warning
    assert str(installed) in warning
    assert str(tmp_path / "installs" / "checkout") in warning


def test_handle_launch_keeps_the_local_launcher_without_a_handoff_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = _install(tmp_path, "installed")
    _host(monkeypatch, local=local, running=_identity(local))
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "stackemic.adapters.asgi.launcher.resolve_and_serve",
        lambda app_name, *, host, port: calls.append((app_name, host, port)),
    )

    assert launch.handle_launch(Namespace(app="shop", surface="asgi")) == 0
    assert calls == [("shop", "127.0.0.1", 8000)]


def test_unknown_surface_fails_before_any_runtime_probe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        handoff,
        "running_installation_handoff",
        lambda _app: pytest.fail("an unknown surface must not probe the runtime"),
    )

    assert launch.handle_launch(Namespace(app="shop", surface="unknown")) == 1
    assert "Unknown surface" in capsys.readouterr().out


def test_handoff_module_exports() -> None:
    assert set(handoff.__all__) >= {
        "HandoffTarget",
        "installation_cli",
        "run_handoff",
        "running_installation_handoff",
    }
