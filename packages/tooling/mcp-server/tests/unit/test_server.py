from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic_mcp import server


def test_parser_accepts_fixed_project_root() -> None:
    args = server.build_parser().parse_args(
        [
            "--project-root",
            "/workspace/project",
            "--projects-root",
            "/workspace/apps",
            "--projects-root",
            "/workspace/tools",
            "--enable-runtime-control",
        ]
    )

    assert args.project_root == "/workspace/project"
    assert args.projects_root == ["/workspace/apps", "/workspace/tools"]
    assert args.enable_runtime_control is True


def test_enable_runtime_control_flag() -> None:
    default = server.build_parser().parse_args([])
    enabled = server.build_parser().parse_args(["--enable-runtime-control"])

    assert default.enable_runtime_control is False
    assert enabled.enable_runtime_control is True


def test_main_prints_version_without_starting_runtime(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        server,
        "create_app",
        lambda root: (_ for _ in ()).throw(AssertionError("runtime started")),
    )

    with pytest.raises(SystemExit) as exit_info:
        server.main(["--version"])

    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"stackemic-mcp {server.__version__}\n"


def test_main_runs_generated_stackemic_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    generated = SimpleNamespace(run=lambda **options: calls.append(("run", options)))
    runtime = SimpleNamespace(
        mcp=SimpleNamespace(server=lambda name: calls.append(name) or generated)
    )
    monkeypatch.setattr(
        server,
        "create_app",
        lambda root, *, project_roots, enable_runtime_control: (
            calls.append((root, project_roots, enable_runtime_control)) or runtime
        ),
    )

    assert (
        server.main(
            [
                "--project-root",
                "/workspace/project",
                "--projects-root",
                "/workspace/apps",
            ]
        )
        == 0
    )
    assert calls == [
        ("/workspace/project", ("/workspace/apps",), False),
        "developer",
        ("run", {"show_banner": False}),
    ]


def test_main_reports_startup_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        server,
        "create_app",
        lambda root, **kwargs: (_ for _ in ()).throw(ValueError(f"invalid root: {root}")),
    )

    assert server.main(["--project-root", "missing"]) == 1
    assert capsys.readouterr().err == "Error: invalid root: missing\n"
