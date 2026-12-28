from __future__ import annotations

from argparse import Namespace

import pytest
from stackemic.tooling.commands import launch
from stackemic.tooling.parser import build_parser


def test_launch_parser_parses_asgi_listener_options() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "launch",
            "demo",
            "asgi",
            "--host",
            "0.0.0.0",
            "--port",
            "9000",
        ]
    )

    assert args.command == "launch"
    assert args.app == "demo"
    assert args.surface == "asgi"
    assert args.host == "0.0.0.0"
    assert args.port == 9000
    assert not hasattr(args, "reload")
    assert args.command_args == ()


def test_launch_parser_rejects_removed_asgi_reload_mode() -> None:
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["launch", "demo", "asgi", "--reload"])


def test_launch_parser_forwards_cli_args_after_separator() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "launch",
            "demo",
            "cli",
            "--",
            "user",
            "list",
            "--output",
            "json",
        ]
    )

    assert args.app == "demo"
    assert args.surface == "cli"
    assert args.command_args == ["--", "user", "list", "--output", "json"]


@pytest.mark.parametrize(
    ("command_args", "expected"),
    [
        (("users", "list"), ["users", "list"]),
        (("--", "users", "list"), ["users", "list"]),
        ((), []),
    ],
)
def test_handle_launch_delegates_cli_surface(
    command_args: tuple[str, ...],
    expected: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(
        "stackemic.adapters.cli.launcher.main",
        lambda *, app_name, argv: calls.append((app_name, argv)) or 42,
    )

    args = Namespace(app="demo", surface="cli", command_args=command_args)
    assert launch.handle_launch(args) == 42
    assert calls == [("demo", expected)]


def test_handle_launch_delegates_mcp_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "stackemic.adapters.fastmcp.launcher.main",
        lambda argv: calls.append(argv) or 0,
    )

    args = Namespace(app="demo", surface="mcp", server="admin")
    assert launch.handle_launch(args) == 0
    assert calls == [["--app", "demo", "--server", "admin"]]


def test_handle_launch_delegates_asgi_to_os_user_runtime_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "stackemic.adapters.asgi.launcher.resolve_and_serve",
        lambda app_name, *, host, port: calls.append((app_name, host, port)),
    )

    args = Namespace(app="demo", surface="asgi", host="0.0.0.0", port=8080)
    assert launch.handle_launch(args) == 0
    assert calls == [("demo", "0.0.0.0", 8080)]


def test_handle_launch_asgi_uses_listener_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "stackemic.adapters.asgi.launcher.resolve_and_serve",
        lambda app_name, *, host, port: calls.append((app_name, host, port)),
    )

    assert launch.handle_launch(Namespace(app="demo", surface="asgi")) == 0
    assert calls == [("demo", "127.0.0.1", 8000)]


def test_handle_launch_asgi_reports_runtime_failure(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "stackemic.adapters.asgi.launcher.resolve_and_serve",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("unavailable")),
    )

    assert launch.handle_launch(Namespace(app="demo", surface="asgi")) == 1
    assert "unavailable" in capsys.readouterr().err


def test_handle_launch_rejects_unknown_surface(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert launch.handle_launch(Namespace(app="demo", surface="unknown")) == 1
    assert "Unknown surface" in capsys.readouterr().out
