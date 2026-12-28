"""Acceptance tests for adapter-owned installed-app commands.

These tests exercise the public boundary without importing an application's runtime.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)


def test_plain_function_becomes_typed_cli_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from stackemic.tooling.toolbox.registry import dispatch_command, mount_command_groups

    calls = []
    context = object()

    def install(project: Path, *, server: str | None = None, context: object) -> int:
        """Install the named MCP surface."""
        calls.append((project, server, context))
        return 0

    parser = argparse.ArgumentParser(prog="stackemic")
    mount_command_groups(parser, {"mcp": {"install": install}})
    project = tmp_path / "shop"
    arguments = parser.parse_args(["mcp", "install", str(project), "--server", "support"])

    assert dispatch_command(arguments, context) == 0
    assert calls == [(project, "support", context)]
    with pytest.raises(SystemExit) as help_exit:
        parser.parse_args(["mcp", "install", "--help"])
    assert help_exit.value.code == 0
    assert "Install the named MCP surface." in capsys.readouterr().out


def test_root_cli_routes_project_tool_without_adapter_specific_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.cli import main

    project = tmp_path / "shop"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="shop"\nversion="0.1.0"\n')
    calls: list[tuple[Path, tuple[str, ...]]] = []

    def bootstrap(path: Path, argv: tuple[str, ...], *, extras: tuple[str, ...] = ()) -> int:
        calls.append((path, argv))
        return 0

    monkeypatch.setattr("stackemic.tooling.commands.tool.bootstrap_project_command", bootstrap)
    assert main(["tool", "mcp", "install", str(project)]) == 0
    assert calls == [(project, ("mcp", "install"))]


def test_project_command_uses_project_dependencies_without_importing_source_in_uvx(
    tmp_path: Path,
) -> None:
    from stackemic.tooling.toolbox.bootstrap import bootstrap_project_command

    project = tmp_path / "shop"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="shop"\nversion="0.1.0"\n')
    calls: list[tuple[list[str], Path]] = []

    def run(argv: list[str], *, cwd: Path, **kwargs: object) -> SimpleNamespace:
        calls.append((argv, cwd))
        return SimpleNamespace(returncode=0)

    assert bootstrap_project_command(project, ("mcp", "install"), run=run) == 0
    assert len(calls) == 1
    argv, cwd = calls[0]
    assert argv[:4] == ["uv", "run", "--project", str(project)]
    assert argv[-5:] == ["-m", "stackemic.tooling.toolbox.cli", "mcp", "install", str(project)]
    assert "-I" in argv
    assert cwd != project


def test_command_registry_rejects_collisions_and_unsupported_signatures() -> None:
    from stackemic.tooling.toolbox.registry import mount_command_groups

    def install(project: Path, *, context: object) -> int:
        return 0

    parser = argparse.ArgumentParser()
    with pytest.raises(ValueError, match="duplicate|conflict"):
        mount_command_groups(
            parser, {"mcp": {"install": install}}, reserved_paths=(("mcp", "install"),)
        )

    def ambiguous(*args: str) -> None:
        pass

    with pytest.raises(TypeError, match="args|variadic|unsupported"):
        mount_command_groups(argparse.ArgumentParser(), {"mcp": {"install": ambiguous}})


def test_cli_and_mcp_adapters_publish_plain_command_functions() -> None:
    from stackemic.adapters.cli.toolbox import COMMANDS as cli_commands
    from stackemic.adapters.fastmcp.toolbox import COMMANDS as mcp_commands

    assert "install" in cli_commands
    assert "install" in mcp_commands
    assert all(callable(handler) for handler in (*cli_commands.values(), *mcp_commands.values()))
    assert not hasattr(cli_commands["install"], "__stackemic_command__")


def test_mcp_entries_and_credential_take_their_options() -> None:
    """The app environment only describes the servers and creates a credential: the outer CLI
    writes the coding agents."""
    from stackemic.adapters.fastmcp.toolbox import COMMANDS as mcp_commands
    from stackemic.tooling.toolbox.registry import mount_command_groups

    assert not {"config", "connect", "disconnect", "entry"} & set(mcp_commands)
    parser = argparse.ArgumentParser()
    mount_command_groups(parser, {"mcp": mcp_commands})
    parsed = parser.parse_args(
        ["mcp", "entries", "shop", "--profile", "live", "--environment-file", "shop.env"]
    )
    assert (parsed.profile, parsed.environment_file) == ("live", Path("shop.env"))
    parsed = parser.parse_args(["mcp", "credential", "shop", "support", "--user", "ada"])
    assert (parsed.server, parsed.user, parsed.profile) == ("support", "ada", None)
    parsed = parser.parse_args(["mcp", "environment", "shop", "--remove"])
    assert (parsed.file, parsed.remove) == (None, True)


@pytest.mark.parametrize(
    ("manifest", "interface", "target"),
    [
        ("packages/adapters/cli/pyproject.toml", "cli", "stackemic.adapters.cli.toolbox:COMMANDS"),
        (
            "packages/adapters/fastmcp/pyproject.toml",
            "mcp",
            "stackemic.adapters.fastmcp.toolbox:COMMANDS",
        ),
    ],
)
def test_adapter_package_publishes_its_commands(
    manifest: str,
    interface: str,
    target: str,
) -> None:
    root = Path(__file__).resolve().parents[4]
    data = tomllib.loads((root / manifest).read_text(encoding="utf-8"))
    assert data["project"]["entry-points"]["stackemic.adapter_commands"][interface] == target


def _wheel(
    tmp_path: Path,
    *,
    adapter_entry: str = "mcp.support",
    executable: str | None = "shop-mcp",
    extra_scripts: str = "",
) -> Path:
    wheel = tmp_path / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        payload = f"_stackemic_applications/{application_payload_key('shop', 'shop')}"
        archive.writestr(f"{payload}/app.py", "api = None\n")
        archive.writestr(f"{payload}/mcp.py", "support = None\n")
        archive.writestr(
            "shop-0.1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: shop\nVersion: 0.1.0\n"
        )
        archive.writestr(
            "shop-0.1.0.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        scripts = (
            f"{executable} = stackemic.adapters.fastmcp.launcher:main\n"
            if executable is not None
            else ""
        )
        archive.writestr(
            "shop-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\n"
            + scripts
            + extra_scripts
            + "[stackemic.apps]\n"
            + f"shop = {APPLICATION_EXPORT_VALUE}\n"
            + "[stackemic.adapter-applications]\n"
            + f"4-shop.{adapter_entry} = {ADAPTER_APPLICATION_EXPORT_VALUE}\n",
        )
    return wheel


def test_install_plan_selects_exact_declared_mcp_export(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    plan = plan_install(_wheel(tmp_path), interface="mcp", surface="support")

    assert plan.distribution == "shop"
    assert plan.application == "shop"
    assert plan.interface == "mcp"
    assert plan.surface == "support"
    assert plan.executable == "shop-mcp"
    assert plan.export_names == ("support",)
    assert plan.version == "0.1.0"
    assert len(plan.payload_hashes) == 2


def _src_wheel(tmp_path: Path, *, adapter_value: str = "shop_pkg.mcp:support") -> Path:
    wheel = tmp_path / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("shop_pkg/__init__.py", "")
        archive.writestr("shop_pkg/app.py", "api = None\n")
        archive.writestr("shop_pkg/mcp.py", "support = None\n")
        archive.writestr("shop_pkg/domains/__init__.py", "")
        archive.writestr(
            "shop-0.1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: shop\nVersion: 0.1.0\n"
        )
        archive.writestr(
            "shop-0.1.0.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(
            "shop-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\n"
            "shop-mcp = stackemic.adapters.fastmcp.launcher:main\n"
            "[stackemic.apps]\n"
            "shop = shop_pkg.app:api\n"
            "[stackemic.adapter-applications]\n"
            f"4-shop.mcp.support = {adapter_value}\n",
        )
    return wheel


def test_install_plan_accepts_src_layout_wheel_and_hashes_the_package(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    plan = plan_install(_src_wheel(tmp_path), interface="mcp", surface="support")

    assert plan.export_names == ("support",)
    assert [name for name, _digest in plan.payload_hashes] == [
        "shop_pkg/__init__.py",
        "shop_pkg/app.py",
        "shop_pkg/domains/__init__.py",
        "shop_pkg/mcp.py",
    ]


@pytest.mark.parametrize(
    "adapter_value", ("shop_pkg.cli:support", "other.mcp:support", ADAPTER_APPLICATION_EXPORT_VALUE)
)
def test_install_plan_rejects_src_adapter_value_outside_its_package_module(
    tmp_path: Path, adapter_value: str
) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    with pytest.raises(ValueError, match="must declare 'shop_pkg.mcp:support'"):
        plan_install(_src_wheel(tmp_path, adapter_value=adapter_value), "mcp", "support")


def test_install_runs_uv_once_for_whole_distribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox.install import install_wheel, plan_install

    wheel = _wheel(tmp_path)
    plan = plan_install(wheel, interface="mcp", surface="support")
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._tool_paths",
        lambda: (tmp_path / "tools", tmp_path / "bin"),
    )
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    install_wheel(plan, run=run)

    assert calls == [["uv", "tool", "install", str(wheel)]]


def test_local_path_dependencies_are_built_for_isolated_tool(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import build_local_dependency_wheels

    project = tmp_path / "app"
    dependency = tmp_path / "support"
    project.mkdir()
    dependency.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.1.0"\n'
        'dependencies = ["support>=0.2,<0.3"]\n'
        '[tool.uv.sources]\nsupport = { path = "../support" }\n'
    )
    (dependency / "pyproject.toml").write_text(
        '[project]\nname = "support"\nversion = "0.2.0"\ndependencies = []\n'
    )
    built: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        built.append(argv)
        folder = Path(argv[argv.index("--out-dir") + 1])
        (folder / "support-0.2.0-py3-none-any.whl").write_bytes(b"wheel")
        return SimpleNamespace(returncode=0, stderr="")

    wheels = build_local_dependency_wheels(project, tmp_path / "wheels", run=run)
    assert [wheel.name for wheel in wheels] == ["support-0.2.0-py3-none-any.whl"]
    assert len(built) == 1 and built[0][-1] == str(dependency)


def test_workspace_dependency_uses_root_source_and_builds_transitive_paths(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import build_local_dependency_wheels

    app = tmp_path / "packages" / "app"
    support = tmp_path / "packages" / "support"
    helper = tmp_path / "packages" / "helper"
    for directory, name, version, dependencies in (
        (app, "app", "0.1.0", '["support>=0.2,<0.3"]'),
        (support, "support", "0.2.0", '["helper>=0.1,<0.2"]'),
        (helper, "helper", "0.1.0", "[]"),
    ):
        directory.mkdir(parents=True)
        (directory / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = {dependencies}\n'
        )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n'
        "[tool.uv.sources]\nsupport = { workspace = true }\n"
        'helper = { path = "packages/helper" }\n'
    )
    paths: list[Path] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        directory = Path(argv[-1])
        paths.append(directory)
        name = directory.name
        version = "0.2.0" if name == "support" else "0.1.0"
        (
            Path(argv[argv.index("--out-dir") + 1]) / f"{name}-{version}-py3-none-any.whl"
        ).write_bytes(b"wheel")
        return SimpleNamespace(returncode=0, stderr="")

    wheels = build_local_dependency_wheels(app, tmp_path / "wheels", run=run)
    assert [wheel.name for wheel in wheels] == [
        "helper-0.1.0-py3-none-any.whl",
        "support-0.2.0-py3-none-any.whl",
    ]
    assert paths == [support, helper]


def test_local_dependency_version_mismatch_stops_before_uv_mutation(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import build_local_dependency_wheels

    project = tmp_path / "app"
    support = tmp_path / "support"
    project.mkdir()
    support.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0.1.0"\n'
        'dependencies = ["support>=0.3"]\n'
        '[tool.uv.sources]\nsupport = { path = "../support" }\n'
    )
    (support / "pyproject.toml").write_text('[project]\nname = "support"\nversion = "0.2.0"\n')
    with pytest.raises(ValueError, match="does not satisfy"):
        build_local_dependency_wheels(project, tmp_path / "wheels")


def test_invalid_payload_syntax_stops_before_install(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    wheel = _wheel(tmp_path)
    with ZipFile(wheel) as archive:
        payload = next(name for name in archive.namelist() if name.endswith("/mcp.py"))
    revised = tmp_path / "revised" / wheel.name
    revised.parent.mkdir()
    with ZipFile(wheel) as original, ZipFile(revised, "w") as updated:
        for name in original.namelist():
            updated.writestr(name, "def broken(:\n" if name == payload else original.read(name))
    with pytest.raises(ValueError, match="Invalid application payload Python syntax.*mcp.py"):
        plan_install(revised, "mcp", "support")


def test_install_wheel_passes_locked_requirements_and_local_wheels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.toolbox.install import install_wheel, plan_install

    plan = plan_install(_wheel(tmp_path), "mcp", "support")
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._tool_paths",
        lambda: (tmp_path / "tools", tmp_path / "bin"),
    )
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    local = tmp_path / "support.whl"
    requirements = tmp_path / "locked-requirements.txt"
    install_wheel(plan, local_wheels=(local,), requirements=requirements, run=run)
    assert calls == [
        [
            "uv",
            "tool",
            "install",
            str(plan.wheel),
            "--with",
            str(local),
            "--with-requirements",
            str(requirements),
        ]
    ]


def test_failed_uv_install_identifies_dependency_without_exposing_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.toolbox.install import install_wheel, plan_install

    plan = plan_install(_wheel(tmp_path), "mcp", "support")
    plan = replace(
        plan, requirements=("support>=0.2,<0.3", "private @ https://token@example.invalid/pkg.whl")
    )
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._tool_paths",
        lambda: (tmp_path / "tools", tmp_path / "bin"),
    )

    def failed(argv: list[str], **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(returncode=1, stderr="No solution found for support: secret://token")

    with pytest.raises(RuntimeError, match="dependency resolution") as error:
        install_wheel(plan, run=failed)
    assert "support" in str(error.value)
    assert "token" not in str(error.value)


def test_locked_sources_export_workspace_wheel_git_pin_and_requested_extras(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    root = tmp_path / "workspace"
    app = root / "packages" / "shop"
    support = root / "packages" / "support"
    for directory in (app, support):
        directory.mkdir(parents=True)
    (root / "uv.lock").write_text("lockfile")
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    (app / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.1.0"\n'
        'dependencies = ["support>=0.2", "stackemic[starlette,mcp]>=0.3"]\n'
    )
    (support / "pyproject.toml").write_text('[project]\nname = "support"\nversion = "0.2.0"\n')
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(argv)
        if argv[:2] == ["uv", "export"]:
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "-e ./packages/support\n"
                    "stackemic @ git+ssh://git@github.com/org/repo@012345#subdirectory=packages/root\n"
                    "stackemic-starlette==0.3.0\n"
                ),
                stderr="",
            )
        (Path(argv[argv.index("--out-dir") + 1]) / "support-0.2.0-py3-none-any.whl").write_bytes(
            b"wheel"
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    sources = prepare_install_sources(app, "shop", tmp_path / "build", run=run)
    assert [item.name for item in sources.local_wheels] == ["support-0.2.0-py3-none-any.whl"]
    exported = sources.requirements.read_text()
    assert "git+ssh://git@github.com/org/repo@012345" in exported
    assert "stackemic-starlette==0.3.0" in exported
    assert "packages/support" not in exported
    assert calls[0][:3] == ["uv", "export", "--project"]
    assert "--locked" in calls[0] and "--no-emit-project" in calls[0]


def test_source_mapped_project_without_lock_fails_closed(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.1.0"\n'
        'dependencies = ["shop-git>=0.2"]\n'
        '[tool.uv.sources]\nshop-git = { git = "https://example.invalid/shop-git" }\n'
    )
    with pytest.raises(ValueError, match="uv.lock"):
        prepare_install_sources(tmp_path, "shop", tmp_path / "output")


def test_locked_relative_path_source_becomes_wheel_not_broken_requirement(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    app = tmp_path / "shop"
    support = tmp_path / "shop-support"
    app.mkdir()
    support.mkdir()
    (app / "uv.lock").write_text("lockfile")
    (app / "pyproject.toml").write_text('[project]\nname = "shop"\nversion = "0.1.0"\n')
    (support / "pyproject.toml").write_text('[project]\nname = "shop-support"\nversion = "0.2.0"\n')

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        if argv[:2] == ["uv", "export"]:
            return SimpleNamespace(returncode=0, stdout="../shop-support\n", stderr="")
        (
            Path(argv[argv.index("--out-dir") + 1]) / "shop_support-0.2.0-py3-none-any.whl"
        ).write_bytes(b"wheel")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    sources = prepare_install_sources(app, "shop", tmp_path / "build", run=run)
    assert [item.name for item in sources.local_wheels] == ["shop_support-0.2.0-py3-none-any.whl"]
    assert "shop-support" not in sources.requirements.read_text()


def _locked_app(tmp_path: Path, *directories: str) -> Path:
    """An application with a uv.lock, and sibling local sources that all declare `dep`."""

    app = tmp_path / "shop"
    app.mkdir()
    (app / "uv.lock").write_text("lockfile")
    (app / "pyproject.toml").write_text('[project]\nname = "shop"\nversion = "0.1.0"\n')
    for directory in directories:
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "pyproject.toml").write_text(
            '[project]\nname = "dep"\nversion = "0.2.0"\n'
        )
    return app


def _locked_export(exported: str, builds: list[list[str]]) -> object:
    """Fake `uv export` with `exported`, and record each `uv build` that makes a dep wheel."""

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        if argv[:2] == ["uv", "export"]:
            return SimpleNamespace(returncode=0, stdout=exported, stderr="")
        builds.append(argv)
        out_dir = Path(argv[argv.index("--out-dir") + 1])
        (out_dir / "dep-0.2.0-py3-none-any.whl").write_bytes(b"wheel")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return run


@pytest.mark.parametrize(
    ("line", "directory"),
    [
        ("-e ../dep ; sys_platform == '{platform}'", "dep"),
        ("../dep ; sys_platform == '{platform}'", "dep"),
        ("-e ../dep;v2", "dep;v2"),
    ],
    ids=["editable-with-marker", "path-with-marker", "semicolon-in-path"],
)
def test_locked_local_source_builds_its_path_without_the_marker(
    tmp_path: Path, line: str, directory: str
) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    app = _locked_app(tmp_path, directory)
    builds: list[list[str]] = []
    run = _locked_export(line.format(platform=sys.platform) + "\n", builds)

    sources = prepare_install_sources(app, "shop", tmp_path / "build", run=run)

    assert [item.name for item in sources.local_wheels] == ["dep-0.2.0-py3-none-any.whl"]
    assert [argv[-1] for argv in builds] == [str((tmp_path / directory).resolve())]
    assert sources.requirements.read_text() == "\n"


def test_locked_relative_wheel_is_required_by_its_full_address(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    app = _locked_app(tmp_path)
    (tmp_path / "wheels").mkdir()
    wheel = tmp_path / "wheels/ready_made-0.2.0-py3-none-any.whl"
    wheel.write_bytes(b"ready")
    builds: list[list[str]] = []
    run = _locked_export("../wheels/ready_made-0.2.0-py3-none-any.whl\n", builds)

    sources = prepare_install_sources(app, "shop", tmp_path / "build", run=run)

    assert sources.requirements.read_text() == f"{wheel.resolve().as_uri()}\n"
    assert sources.local_wheels == ()
    assert builds == []


def test_locked_local_source_excluded_by_its_marker_is_not_built(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    app = _locked_app(tmp_path)
    builds: list[list[str]] = []
    run = _locked_export(
        "-e ../absent ; sys_platform == 'no-such-platform'\nhttpx==0.28.1\n", builds
    )

    sources = prepare_install_sources(app, "shop", tmp_path / "build", run=run)

    assert sources.local_wheels == ()
    assert builds == []
    assert sources.requirements.read_text() == "httpx==0.28.1\n"


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("-e ../absent ; sys_platform == '{platform}'", "'../absent' has no pyproject.toml"),
        ("-e .", "'.' is the application"),
    ],
    ids=["missing", "application"],
)
def test_locked_local_source_errors_name_the_locked_path(
    tmp_path: Path, line: str, message: str
) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    app = _locked_app(tmp_path)
    builds: list[list[str]] = []
    run = _locked_export(line.format(platform=sys.platform) + "\n", builds)

    with pytest.raises(ValueError, match=re.escape(message)) as error:
        prepare_install_sources(app, "shop", tmp_path / "build", run=run)
    assert "sys_platform" not in str(error.value)
    assert builds == []


def test_locked_source_export_failure_stops_before_install(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.local_sources import prepare_install_sources

    (tmp_path / "uv.lock").write_text("lockfile")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "shop"\nversion = "0.1.0"\n')

    def failed(argv: list[str], **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=1, stdout="", stderr="lockfile needs to be updated; token=secret"
        )

    with pytest.raises(RuntimeError, match="uv.lock.*current") as error:
        prepare_install_sources(tmp_path, "shop", tmp_path / "build", run=failed)
    assert "secret" not in str(error.value)


def test_locked_rollback_snapshot_rejects_modified_requirements(tmp_path: Path) -> None:
    import hashlib

    from stackemic.tooling.toolbox.management import _verified_requirements

    locked = tmp_path / "requirements.txt"
    locked.write_text("package==1.0\n")
    record = {
        "locked_requirements": str(locked),
        "locked_requirements_hash": hashlib.sha256(locked.read_bytes()).hexdigest(),
    }
    assert _verified_requirements(record) == locked
    locked.write_text("package==2.0\n")
    with pytest.raises(LookupError, match="missing or changed"):
        _verified_requirements(record)


def test_local_rollback_snapshot_rejects_modified_wheel(tmp_path: Path) -> None:
    import hashlib

    from stackemic.tooling.toolbox.management import _verified_local_wheels

    wheel = tmp_path / "support-0.2.0-py3-none-any.whl"
    wheel.write_bytes(b"trusted")
    record = {
        "local_wheels": [str(wheel)],
        "local_wheel_hashes": {str(wheel): hashlib.sha256(b"trusted").hexdigest()},
    }
    assert _verified_local_wheels(record) == (wheel,)
    wheel.write_bytes(b"different")
    with pytest.raises(LookupError, match="missing or changed"):
        _verified_local_wheels(record)


def test_resolver_error_names_missing_dependency_without_leaking_source_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.toolbox.install import install_wheel, plan_install

    plan = replace(
        plan_install(_wheel(tmp_path), "mcp", "support"),
        requirements=("example-builtins>=0.2", "private @ https://secret@example.invalid/a.whl"),
    )
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._tool_paths",
        lambda: (tmp_path / "tools", tmp_path / "bin"),
    )

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=1,
            stderr=(
                "No solution found when resolving dependencies: Because example-builtins "
                "was not found in the package registry. token=secret"
            ),
        )

    with pytest.raises(RuntimeError, match="example-builtins.*not found") as error:
        install_wheel(plan, run=run)
    assert "secret" not in str(error.value)


def test_failed_fresh_install_probe_removes_only_selected_distribution(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import install_verified, plan_install

    plan = plan_install(_wheel(tmp_path), interface="mcp", surface="support")
    events: list[str] = []

    def install() -> None:
        events.append("install")

    def probe() -> None:
        events.append("probe")
        raise RuntimeError("wrong installed target")

    def remove(distribution: str) -> None:
        events.append(f"remove:{distribution}")

    with pytest.raises(RuntimeError, match="wrong installed target"):
        install_verified(plan, install=install, probe=probe, remove=remove)

    assert events == ["install", "probe", "remove:shop"]


def test_metadata_write_and_cleanup_failures_are_both_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from stackemic.tooling.toolbox.install import build_project_wheel

    wheel = _wheel(tmp_path)
    project = tmp_path / "source"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "shop"\nversion = "0.1.0"\n')

    def build(argv: list[str], **kwargs: object) -> SimpleNamespace:
        shutil.copyfile(wheel, Path(argv[argv.index("--out-dir") + 1]) / wheel.name)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install.install_verified", lambda plan, **kwargs: None
    )
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.management._state",
        lambda app: (_ for _ in ()).throw(LookupError("not installed")),
    )
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.management._save",
        lambda plan, project, wheel, **kwargs: (_ for _ in ()).throw(RuntimeError("secret")),
    )
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._uv_output",
        lambda argv: (_ for _ in ()).throw(RuntimeError("cleanup secret")),
    )
    with pytest.raises(RuntimeError, match="metadata failed.*cleanup failed") as error:
        build_project_wheel(
            project,
            script_target="stackemic.adapters.fastmcp.launcher:main",
            interface="mcp",
            surface="support",
            run=build,
        )
    assert "secret" not in str(error.value)


def test_installed_probe_uses_tool_interpreter_and_exact_surface(tmp_path: Path) -> None:
    import json

    from stackemic.tooling.toolbox.install import plan_install, verify_installed
    from stackemic.tooling.toolbox.probe_protocol import PROBE_PROTOCOL

    plan = plan_install(_wheel(tmp_path), interface="mcp", surface="support")
    python = tmp_path / "tools" / "shop" / "bin" / "python"
    calls: list[tuple[list[str], dict[str, object]]] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    verify_installed(plan, installed_python=python, run=run)

    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == [str(python), "-I", "-m", "stackemic.tooling.toolbox.probe"]
    request = json.loads(str(kwargs["input"]))
    assert request["protocol"] == PROBE_PROTOCOL
    assert {key: request[key] for key in ("application", "interface", "surface")} == {
        "application": "shop",
        "interface": "mcp",
        "surface": "support",
    }
    assert request["export_names"] == ["support"]
    assert request["executable"] == "shop-mcp"
    assert request["distribution_name"] == "shop"
    assert request["version"] == "0.1.0"
    assert request["script_target"] == "stackemic.adapters.fastmcp.launcher:main"
    assert request["extras"] == []


def _probe_result(returncode: int, stderr: str) -> object:
    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

    return run


def test_probe_exit_two_reports_protocol_mismatch(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import (
        ProbeProtocolError,
        plan_install,
        verify_installed,
    )

    plan = plan_install(_wheel(tmp_path), interface="mcp", surface="support")
    # A probe with another protocol rejects the request before it imports the app.
    run = _probe_result(2, "Probe requires exact wheel and export identities.\n")
    with pytest.raises(ProbeProtocolError, match="exit 2: probe protocol differs"):
        verify_installed(plan, installed_python=tmp_path / "python", run=run)


def test_probe_failure_reason_is_relayed_without_protocol_error(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import (
        ProbeProtocolError,
        plan_install,
        verify_installed,
    )

    plan = plan_install(_wheel(tmp_path), interface="mcp", surface="support")
    run = _probe_result(
        1, "secret\nSTACKEMIC_TOOLBOX_PROBE_ERROR:private payload hash differs from built wheel\n"
    )
    with pytest.raises(RuntimeError) as error:
        verify_installed(plan, installed_python=tmp_path / "python", run=run)
    assert not isinstance(error.value, ProbeProtocolError)
    assert "exit 1: private payload hash differs from built wheel" in str(error.value)
    assert "secret" not in str(error.value)


def _probe_request(**changes: object) -> dict[str, object]:
    from stackemic.tooling.toolbox.probe_protocol import PROBE_PROTOCOL

    request: dict[str, object] = {
        "protocol": PROBE_PROTOCOL,
        "application": "shop",
        "interface": "app",
        "surface": "",
        "export_names": [],
        "executable": "shop-serve",
        "distribution_name": "shop",
        "version": "0.1.0",
        "script_target": "stackemic.adapters.asgi.launcher:main",
        "payload_hashes": {},
        "scripts": {},
        "requirements": [],
        "extras": [],
    }
    request.update(changes)
    return {key: value for key, value in request.items() if value is not None}


@pytest.mark.parametrize(
    ("argv", "stdin"),
    [
        (["shop"] * 12, ""),
        ([], "not json"),
        ([], "[]"),
        ([], "__protocol_0__"),
        ([], "__protocol_true__"),
        ([], "__missing_field__"),
        ([], "__unknown_field__"),
    ],
)
def test_probe_rejects_other_protocols_with_controlled_reason(
    argv: list[str],
    stdin: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    from stackemic.tooling.toolbox import probe

    payloads = {
        "__protocol_0__": _probe_request(protocol=0),
        "__protocol_true__": _probe_request(protocol=True),
        "__missing_field__": _probe_request(extras=None),
        "__unknown_field__": _probe_request(auto_commit=True),
    }
    if stdin in payloads:
        stdin = json.dumps(payloads[stdin])
    monkeypatch.setattr(probe, "probe", lambda **_: pytest.fail("Probe must not run"))

    assert probe.main(argv, stdin=stdin) == 2
    assert capsys.readouterr().err.splitlines() == [
        "STACKEMIC_TOOLBOX_PROBE_ERROR:probe protocol differs"
    ]


def test_probe_accepts_current_protocol_request(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from stackemic.tooling.toolbox import probe

    received: list[dict[str, object]] = []
    monkeypatch.setattr(probe, "probe", lambda **values: received.append(values))

    request = _probe_request(export_names=["api"], requirements=["x>=1"], extras=["gpu"])
    assert probe.main([], stdin=json.dumps(request)) == 0
    assert received[0]["export_names"] == ("api",)
    assert received[0]["requirements"] == ("x>=1",)
    assert received[0]["extras"] == ("gpu",)
    assert "protocol" not in received[0]


def test_install_plan_defers_named_surface_to_installed_export(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    # The export attribute can be 'admin' while its registered server is 'support'.
    plan = plan_install(
        _wheel(tmp_path, adapter_entry="mcp.admin"), interface="mcp", surface="support"
    )
    assert plan.export_names == ("admin",)
    assert plan.surface == "support"


def test_default_export_attribute_is_not_public_surface(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    plan = plan_install(
        _wheel(
            tmp_path,
            adapter_entry="mcp",
            extra_scripts="shop = stackemic.adapters.cli.launcher:main\n",
        ),
        interface="mcp",
    )
    assert plan.export_names == ("mcp",)
    assert plan.surface is None
    assert set(plan.scripts) == {"shop", "shop-mcp"}


def test_install_plan_rejects_unsafe_script_name(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    wheel = _wheel(tmp_path, extra_scripts="../other = stackemic.adapters.asgi.launcher:main\n")
    with pytest.raises(ValueError, match="script"):
        plan_install(wheel, "mcp", "support")


def test_all_wheel_scripts_are_preflighted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from stackemic.tooling.toolbox.install import install_wheel, plan_install

    plan = plan_install(
        _wheel(
            tmp_path,
            extra_scripts="shop = stackemic.adapters.cli.launcher:main\nshop-serve = stackemic.adapters.asgi.launcher:main\n",
        ),
        "mcp",
        "support",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "shop-serve").write_text("owned by other tool")
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._tool_paths", lambda: (tmp_path / "tools", bin_dir)
    )

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("uv install must not run after any script collision")

    with pytest.raises(FileExistsError, match="shop-serve"):
        install_wheel(plan, run=forbidden)


def test_malformed_zip_is_bounded(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    wheel = tmp_path / "bad.whl"
    wheel.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="Malformed wheel"):
        plan_install(wheel, "mcp")


def test_missing_wheel_metadata_member_is_bounded(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    wheel = tmp_path / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("shop-0.1.0.dist-info/METADATA", "Name: shop\nVersion: 0.1.0\n")
        archive.writestr("shop-0.1.0.dist-info/WHEEL", "Wheel-Version: 1.0\n")
    with pytest.raises(ValueError, match="Malformed wheel"):
        plan_install(wheel, "mcp")


def test_install_plan_rejects_interface_without_executable(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    wheel = _wheel(tmp_path, executable=None)
    with pytest.raises(ValueError, match="mcp|executable|script"):
        plan_install(wheel, interface="mcp", surface="support")
