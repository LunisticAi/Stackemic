"""Public installed-application tool command contract."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from stackemic.runtime.application_service.file_exports import (
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)
from stackemic.tooling.commands import tool as tool_command
from stackemic.tooling.toolbox.bootstrap import (
    TOOL_EXTRAS_ENVIRONMENT_KEY,
    bootstrap_project_command,
)
from stackemic.tooling.toolbox.install import selected_extras, wheel_requirement


@pytest.mark.parametrize(
    ("tokens", "verb", "value"),
    [
        (["plan", "."], "plan", "."),
        (["install", "."], "install", "."),
        (["upgrade", "shop"], "upgrade", "shop"),
        (["uninstall", "shop"], "uninstall", "shop"),
        (["doctor", "shop"], "doctor", "shop"),
        (["list"], "list", None),
    ],
)
def test_shared_tool_parser(tokens: list[str], verb: str, value: str | None) -> None:
    from stackemic.tooling.parser import build_parser

    args = build_parser().parse_args(["tool", *tokens])
    assert args.command == "tool"
    assert args.tool_command == verb
    assert args.tool_args == ([value] if value is not None else [])


def test_adapter_tool_parser_and_project_bootstrap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.cli import main

    calls: list[tuple[Path, tuple[str, ...]]] = []
    monkeypatch.setattr(
        "stackemic.tooling.commands.tool.bootstrap_project_command",
        lambda project, argv, *, extras=(): calls.append((project, argv)) or 0,
    )
    assert main(["tool", "cli", "install", str(tmp_path)]) == 0
    assert calls == [(tmp_path, ("cli", "install"))]


def test_root_cli_preserves_native_tokens_after_separator() -> None:
    from stackemic.tooling.parser import build_parser

    args = build_parser().parse_args(["tool", "cli", "run", "shop", "--", "items", "list"])
    assert args.tool_args == ["run", "shop", "--", "items", "list"]


def test_outer_cli_does_not_consume_native_help(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.cli import main

    calls: list[tuple[str, str, str, list[str]]] = []
    monkeypatch.setattr(
        "stackemic.tooling.commands.tool.management.run_installed",
        lambda app, group, operation, args: calls.append((app, group, operation, args)) or 0,
    )
    assert main(["tool", "cli", "run", "shop", "--", "--help"]) == 0
    assert calls == [("shop", "cli", "run", ["--", "--help"])]


def test_missing_installed_adapter_reports_bounded_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from stackemic.tooling.toolbox import cli

    def servers(app: str, *, context: object) -> int:
        raise LookupError("missing adapter")

    monkeypatch.setattr(cli, "discover_command_groups", lambda: {"mcp": {"servers": servers}})
    assert cli.main(["mcp", "servers", "shop"]) == 1
    assert capsys.readouterr().err == "Toolbox error: missing adapter\n"


def test_http_only_wheel_is_installable(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.install import plan_install

    wheel = tmp_path / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("shop-0.1.0.dist-info/METADATA", "Name: shop\nVersion: 0.1.0\n")
        archive.writestr("shop-0.1.0.dist-info/WHEEL", "Wheel-Version: 1.0\n")
        key = application_payload_key("shop", "shop")
        archive.writestr(f"_stackemic_applications/{key}/app.py", "api = None\n")
        archive.writestr(
            "shop-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\nshop-serve = stackemic.adapters.asgi.launcher:main\n"
            f"[stackemic.apps]\nshop = {APPLICATION_EXPORT_VALUE}\n",
        )
    plan = plan_install(wheel, "app")
    assert plan.application == "shop"
    assert plan.scripts == ("shop-serve",)
    assert plan.export_names == ()


def test_doctor_checks_unselected_executables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox.install import _installed_paths, plan_install

    wheel = tmp_path / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        key = application_payload_key("shop", "shop")
        archive.writestr(f"_stackemic_applications/{key}/app.py", "api = None\n")
        archive.writestr("shop-0.1.0.dist-info/METADATA", "Name: shop\nVersion: 0.1.0\n")
        archive.writestr("shop-0.1.0.dist-info/WHEEL", "Wheel-Version: 1.0\n")
        archive.writestr(
            "shop-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\nshop-serve = stackemic.adapters.asgi.launcher:main\n"
            "shop = stackemic.adapters.cli.launcher:main\n"
            f"[stackemic.apps]\nshop = {APPLICATION_EXPORT_VALUE}\n",
        )
    plan = plan_install(wheel, "app")
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    own = tool_dir / "shop" / "bin"
    own.mkdir(parents=True)
    bin_dir.mkdir()
    (own / "python").write_text("interpreter")
    for script in plan.scripts:
        (own / script).write_text(f"own {script}")
        (bin_dir / script).write_text(f"own {script}")
    (bin_dir / "shop").write_text("other tool")
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.install._tool_paths", lambda: (tool_dir, bin_dir)
    )
    with pytest.raises(LookupError, match="shop"):
        _installed_paths(plan)


def test_legacy_uv_tool_metadata_moves_outside_tool_dir_with_snapshot_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import json

    from stackemic.tooling.toolbox import management

    tool_dir = tmp_path / "tools"
    legacy = tool_dir / ".stackemic-apps"
    legacy.mkdir(parents=True)
    wheels = legacy / "shop-local-0123456789abcdef"
    wheels.mkdir()
    local = wheels / "support-0.2.0-py3-none-any.whl"
    local.write_bytes(b"dependency")
    wheel = legacy / "shop-0.1.0-py3-none-any.whl"
    wheel.write_bytes(b"application")
    locked = legacy / "shop-locked-0123456789abcdef.txt"
    locked.write_text("support==0.2.0\n")
    record = {
        "application": "shop",
        "distribution": "shop",
        "version": "0.1.0",
        "project": str(tmp_path / "shop"),
        "surfaces": [],
        "wheel": str(wheel),
        "local_wheels": [str(local)],
        "local_wheel_hashes": {str(local): hashlib.sha256(local.read_bytes()).hexdigest()},
        "locked_requirements": str(locked),
        "locked_requirements_hash": hashlib.sha256(locked.read_bytes()).hexdigest(),
    }
    # Name must match recorded digest, as in a real managed state file.
    digest = record["locked_requirements_hash"]
    named = legacy / f"shop-locked-{digest[:16]}.txt"
    locked.rename(named)
    record["locked_requirements"] = str(named)
    (legacy / "shop.json").write_text(json.dumps(record))
    monkeypatch.setattr(management, "_tool_paths", lambda: (tool_dir, tmp_path / "bin"))

    migrated = management._state("shop")
    assert not legacy.exists()
    assert management._state_root().parent == tmp_path
    assert Path(migrated["wheel"]).read_bytes() == b"application"
    assert Path(migrated["local_wheels"][0]).read_bytes() == b"dependency"
    assert management._verified_local_wheels(migrated) == (Path(migrated["local_wheels"][0]),)
    assert management._verified_requirements(migrated).read_text() == "support==0.2.0\n"
    assert management._state("shop") == migrated


def test_interrupted_metadata_move_rewrites_old_paths_on_next_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from stackemic.tooling.toolbox import management

    tool_dir = tmp_path / "tools"
    legacy = tool_dir / ".stackemic-apps"
    current = tmp_path / ".tools-stackemic-apps"
    current.mkdir()
    (current / "shop-0.1.0-py3-none-any.whl").write_bytes(b"wheel")
    (current / "shop.json").write_text(
        json.dumps(
            {
                "application": "shop",
                "distribution": "shop",
                "version": "0.1.0",
                "project": str(tmp_path / "shop"),
                "surfaces": [],
                "wheel": str(legacy / "shop-0.1.0-py3-none-any.whl"),
                "local_wheels": [],
                "local_wheel_hashes": {},
                "locked_requirements": None,
                "locked_requirements_hash": None,
            }
        )
    )
    monkeypatch.setattr(management, "_tool_paths", lambda: (tool_dir, tmp_path / "bin"))
    assert management._state("shop")["wheel"] == str(current / "shop-0.1.0-py3-none-any.whl")
    assert json.loads((current / "shop.json").read_text())["wheel"].startswith(str(current))


def test_metadata_move_rejects_conflicting_destination_without_deleting_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.toolbox import management

    tool_dir = tmp_path / "tools"
    old = tool_dir / ".stackemic-apps"
    old.mkdir(parents=True)
    new = tmp_path / ".tools-stackemic-apps"
    new.mkdir()
    (old / "marker").write_text("keep")
    (new / "marker").write_text("keep new")
    monkeypatch.setattr(management, "_tool_paths", lambda: (tool_dir, tmp_path / "bin"))
    with pytest.raises(ValueError, match="conflict"):
        management._state_root()
    assert (old / "marker").read_text() == "keep"
    assert (new / "marker").read_text() == "keep new"


@pytest.mark.parametrize("content", ["{", "[]", '{"wheel": 1}', '{"wheel": "/outside.whl"}'])
def test_invalid_record_does_not_block_other_managed_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
) -> None:
    from stackemic.tooling.toolbox import management

    tool_dir = tmp_path / "tools"
    root = tmp_path / ".tools-stackemic-apps"
    root.mkdir()
    broken = root / "broken.json"
    broken.write_text(content)
    monkeypatch.setattr(management, "_tool_paths", lambda: (tool_dir, tmp_path / "bin"))
    assert management.list_installed() == 0
    assert broken.read_text() == content
    with pytest.raises((ValueError, LookupError)):
        management._state("broken")


@pytest.mark.parametrize("location", ["old", "new", "snapshot"])
def test_metadata_migration_rejects_symlinks_without_modifying_targets(
    tmp_path: Path,
    location: str,
) -> None:
    from stackemic.tooling.toolbox.state_store import state_root

    tool_dir = tmp_path / "tools"
    tool_dir.mkdir()
    old = tool_dir / ".stackemic-apps"
    new = tmp_path / ".tools-stackemic-apps"
    target = tmp_path / "target"
    target.mkdir()
    (target / "marker").write_text("keep")
    if location == "snapshot":
        old.mkdir()
        (old / "snapshot").symlink_to(target, target_is_directory=True)
    else:
        (old if location == "old" else new).symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe|symbolic link"):
        state_root(tool_dir)
    assert (target / "marker").read_text() == "keep"
    assert old.exists() if location != "new" else new.is_symlink()


def test_metadata_destination_file_is_rejected(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.state_store import state_root

    target = tmp_path / ".tools-stackemic-apps"
    target.write_text("keep")
    with pytest.raises(ValueError, match="directory"):
        state_root(tmp_path / "tools")
    assert target.read_text() == "keep"


def test_failed_record_rewrite_preserves_record_and_can_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from stackemic.tooling.toolbox import management, state_store

    tool_dir = tmp_path / "tools"
    legacy = tool_dir / ".stackemic-apps"
    legacy.mkdir(parents=True)
    record = {
        "application": "shop",
        "distribution": "shop",
        "version": "0.1.0",
        "project": str(tmp_path / "shop"),
        "surfaces": [],
        "wheel": str(legacy / "shop-0.1.0-py3-none-any.whl"),
        "local_wheels": [],
        "local_wheel_hashes": {},
    }
    original = json.dumps(record)
    (legacy / "shop.json").write_text(original)
    monkeypatch.setattr(management, "_tool_paths", lambda: (tool_dir, tmp_path / "bin"))
    current = tmp_path / ".tools-stackemic-apps"
    with monkeypatch.context() as patch:

        def fail_replace(*args: object) -> None:
            raise OSError("interrupted record replacement")

        patch.setattr(state_store.os, "replace", fail_replace)
        with pytest.raises(OSError, match="interrupted"):
            management._state("shop")
    assert not legacy.exists()
    assert (current / "shop.json").read_text() == original
    assert not list(current.glob(".stackemic-move-*"))
    assert management._state("shop")["wheel"] == str(current / "shop-0.1.0-py3-none-any.whl")


def test_metadata_roots_remain_distinct_for_custom_uv_tool_directories(tmp_path: Path) -> None:
    from stackemic.tooling.toolbox.state_store import state_root

    first = state_root(tmp_path / "first-tools")
    second = state_root(tmp_path / "second-tools")
    assert first != second
    assert first.parent == second.parent == tmp_path
    assert not first.is_relative_to(tmp_path / "first-tools")
    assert not second.is_relative_to(tmp_path / "second-tools")


def test_doctor_rejects_stale_managed_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.toolbox import management
    from stackemic.tooling.toolbox.install import plan_install

    wheel = tmp_path / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        key = application_payload_key("shop", "shop")
        archive.writestr(f"_stackemic_applications/{key}/app.py", "api = None\n")
        archive.writestr("shop-0.1.0.dist-info/METADATA", "Name: shop\nVersion: 0.1.0\n")
        archive.writestr("shop-0.1.0.dist-info/WHEEL", "Wheel-Version: 1.0\n")
        archive.writestr(
            "shop-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\nshop-serve = stackemic.adapters.asgi.launcher:main\n"
            f"[stackemic.apps]\nshop = {APPLICATION_EXPORT_VALUE}\n",
        )
    assert plan_install(wheel, "app").version == "0.1.0"
    monkeypatch.setattr(
        management,
        "_state",
        lambda app: {"wheel": str(wheel), "distribution": "shop", "version": "9.9.9"},
    )
    monkeypatch.setattr(
        management,
        "_installed_paths",
        lambda plan: pytest.fail("Stale version must fail before inspecting executable"),
    )
    with pytest.raises(ValueError, match="version"):
        management.doctor("shop")


def test_adapter_cannot_claim_internal_core_group() -> None:
    import argparse

    from stackemic.tooling.toolbox.registry import mount_command_groups

    def inspect(app: str, *, context: object) -> int:
        return 0

    with pytest.raises(ValueError, match="core"):
        mount_command_groups(argparse.ArgumentParser(), {"core": {"inspect": inspect}})


def test_native_cli_passthrough_and_optional_help_path() -> None:
    import argparse

    from stackemic.tooling.toolbox.registry import dispatch_command, mount_command_groups

    calls: list[tuple[str, object]] = []

    def run(app: str, args: list[str], *, context: object) -> int:
        calls.append((app, args))
        return 0

    def help(app: str, path: str | None = None, *, context: object) -> int:
        calls.append((app, path))
        return 0

    parser = argparse.ArgumentParser()
    mount_command_groups(parser, {"cli": {"run": run, "help": help}})
    assert (
        dispatch_command(parser.parse_args(["cli", "run", "shop", "--", "users", "list"]), object())
        == 0
    )
    assert dispatch_command(parser.parse_args(["cli", "help", "shop", "users"]), object()) == 0
    assert calls == [("shop", ["users", "list"]), ("shop", "users")]


def test_adapter_commands_are_owned_by_adapter_packages() -> None:
    from stackemic.adapters.cli.toolbox import COMMANDS as cli
    from stackemic.adapters.fastmcp.toolbox import COMMANDS as mcp
    from stackemic.adapters.swagger.toolbox import COMMANDS as swagger

    assert set(cli) == {"install", "commands", "run", "help"}
    assert set(mcp) == {
        "install",
        "servers",
        "inspect",
        "serve",
        "entries",
        "environment",
        "credential",
    }
    assert set(swagger) == {"url", "open"}


def test_third_party_adapter_group_uses_installed_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.cli import main

    calls: list[tuple[str, str, str, list[str]]] = []
    monkeypatch.setattr(
        "stackemic.tooling.commands.tool.management.run_installed",
        lambda app, group, operation, args: calls.append((app, group, operation, args)) or 0,
    )
    assert main(["tool", "audit", "inspect", "shop", "--verbose"]) == 0
    assert calls == [("shop", "audit", "inspect", ["--verbose"])]


def test_internal_core_group_is_not_a_public_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling.cli import main

    monkeypatch.setattr(
        "stackemic.tooling.commands.tool.bootstrap_project_command",
        lambda *args: pytest.fail("Internal core group must not be public"),
    )
    assert main(["tool", "core", "install", str(tmp_path)]) == 1


def test_removed_toolbox_command_has_no_compatibility_alias() -> None:
    from stackemic.tooling.parser import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["toolbox", ".", "cli", "install"])


def _tool_args(command: str, *arguments: str) -> SimpleNamespace:
    return SimpleNamespace(tool_command=command, tool_args=list(arguments))


@pytest.mark.parametrize(
    "arguments,extras",
    [
        (("project", "--extra", "gpu"), ("gpu",)),
        (("--extra=gpu", "project", "--extra", "logs"), ("gpu", "logs")),
        (("project",), ()),
    ],
)
def test_tool_install_passes_selected_extras(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: tuple[str, ...],
    extras: tuple[str, ...],
) -> None:
    seen: dict[str, object] = {}

    def bootstrap(project, argv, *, extras=()):
        seen.update(project=project, argv=argv, extras=extras)
        return 0

    monkeypatch.setattr("stackemic.tooling.toolbox.management.bootstrap_project_command", bootstrap)

    assert tool_command.handle_tool(_tool_args("install", *arguments)) == 0
    assert seen["extras"] == extras
    assert seen["argv"] == ("core", "install")


def test_adapter_install_passes_selected_extras(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def bootstrap(project, argv, *, extras=()):
        seen.update(argv=argv, extras=extras)
        return 0

    monkeypatch.setattr("stackemic.tooling.commands.tool.bootstrap_project_command", bootstrap)

    arguments = ("install", "project", "--name", "x", "--extra", "gpu")
    assert tool_command.handle_tool(_tool_args("mcp", *arguments)) == 0
    assert seen == {"argv": ("mcp", "install", "--name", "x"), "extras": ("gpu",)}


def test_tool_install_refuses_extra_without_a_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert tool_command.handle_tool(_tool_args("install", "project", "--extra")) == 1
    assert "--extra requires a name" in capsys.readouterr().err


def test_bootstrap_hands_extras_to_the_project_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n')
    seen: dict[str, object] = {}

    def run(command, **options):
        seen.update(options)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/uv")

    assert (
        bootstrap_project_command(tmp_path, ("core", "install"), extras=("gpu", "logs"), run=run)
        == 0
    )
    assert seen["env"][TOOL_EXTRAS_ENVIRONMENT_KEY] == "gpu,logs"


def test_uv_requirement_names_the_extras(tmp_path: Path) -> None:
    wheel = tmp_path / "app.whl"

    assert wheel_requirement(wheel, ()) == str(wheel)
    assert wheel_requirement(wheel, ("gpu", "logs")) == f"{wheel}[gpu,logs]"


def test_selected_extras_read_the_outer_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TOOL_EXTRAS_ENVIRONMENT_KEY, raising=False)
    assert selected_extras() == ()
    monkeypatch.setenv(TOOL_EXTRAS_ENVIRONMENT_KEY, "gpu,logs")
    assert selected_extras() == ("gpu", "logs")


def _app_wheel(directory: Path, *, extras: tuple[str, ...] = ()) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    wheel = directory / "shop-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        key = application_payload_key("shop", "shop")
        archive.writestr(f"_stackemic_applications/{key}/app.py", "api = None\n")
        archive.writestr(
            "shop-0.1.0.dist-info/METADATA",
            "Name: shop\nVersion: 0.1.0\n"
            + "".join(f"Provides-Extra: {extra}\n" for extra in extras),
        )
        archive.writestr("shop-0.1.0.dist-info/WHEEL", "Wheel-Version: 1.0\n")
        archive.writestr(
            "shop-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\nshop-serve = stackemic.adapters.asgi.launcher:main\n"
            f"[stackemic.apps]\nshop = {APPLICATION_EXPORT_VALUE}\n",
        )
    return wheel


class _Upgrade(SimpleNamespace):
    """Records what one ``project_upgrade`` run probed and installed."""


def _upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    probe,
    *,
    recorded_extras: tuple[str, ...] = (),
    uv_returncodes: tuple[int, ...] = (0, 0),
) -> _Upgrade:
    from stackemic.tooling.toolbox import management

    project = tmp_path / "shop"
    project.mkdir()
    previous = _app_wheel(tmp_path / "managed", extras=recorded_extras)
    fresh = _app_wheel(tmp_path / "fresh", extras=recorded_extras)
    record = {
        "project": str(project),
        "distribution": "shop",
        "wheel": str(previous),
        "extras": list(recorded_extras),
        "local_wheels": [],
        "locked_requirements": None,
    }
    state = _Upgrade(project=project, previous=previous, fresh=fresh, probed=[], uv=[])
    codes = iter(uv_returncodes)

    def verify(plan):
        state.probed.append(plan)
        probe(plan, len(state.probed))

    def run(argv, **_options):
        state.uv.append(argv)
        return SimpleNamespace(returncode=next(codes), stdout="", stderr="")

    monkeypatch.setattr(management, "_state", lambda app: record)
    monkeypatch.setattr(
        management,
        "_build",
        lambda _project, action: action(management.plan_install(fresh, "app", extras=()), fresh),
    )
    monkeypatch.setattr(management, "verify_installed", verify)
    monkeypatch.setattr(management, "_tool_paths", lambda: (tmp_path / "tools", tmp_path / "bin"))
    monkeypatch.setattr(
        management,
        "prepare_install_sources",
        lambda *_args, **_kwargs: SimpleNamespace(local_wheels=(), requirements=None),
    )
    monkeypatch.setattr(management.subprocess, "run", run)
    monkeypatch.setattr(management, "_save", lambda *_args, **_kwargs: None)
    return state


def _probe_failure(reason: str) -> RuntimeError:
    return RuntimeError(
        f"Installed probe failed for shop.whl (shop.app.<sole export>); exit 1: {reason}."
    )


def test_upgrade_stops_when_installed_probe_protocol_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox import management
    from stackemic.tooling.toolbox.install import ProbeProtocolError

    def probe(plan, call):
        raise ProbeProtocolError("Installed probe failed; exit 2: probe protocol differs.")

    state = _upgrade(tmp_path, monkeypatch, probe)
    with pytest.raises(RuntimeError) as error:
        management.project_upgrade(state.project, "shop")

    message = str(error.value)
    assert "probe protocol" in message
    assert "stackemic tool uninstall shop" in message
    assert f"stackemic tool install {state.project}" in message
    assert state.uv == []
    assert state.previous.is_file()


def test_upgrade_reinstall_command_keeps_recorded_extras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox import management
    from stackemic.tooling.toolbox.install import ProbeProtocolError

    def probe(plan, call):
        raise ProbeProtocolError("Installed probe failed; exit 2: probe protocol differs.")

    state = _upgrade(tmp_path, monkeypatch, probe, recorded_extras=("gpu",))
    with pytest.raises(RuntimeError, match="--extra gpu"):
        management.project_upgrade(state.project, "shop")


def test_upgrade_blocks_on_real_prior_probe_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox import management

    def probe(plan, call):
        raise _probe_failure("private payload hash differs from built wheel")

    state = _upgrade(tmp_path, monkeypatch, probe)
    with pytest.raises(RuntimeError, match="private payload hash differs from built wheel"):
        management.project_upgrade(state.project, "shop")
    assert state.uv == []


def test_upgrade_probes_prior_install_with_recorded_extras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox import management

    state = _upgrade(tmp_path, monkeypatch, lambda plan, call: None, recorded_extras=("gpu",))
    assert management.project_upgrade(state.project, "shop") == 0
    assert state.probed[0].wheel == state.previous
    assert state.probed[0].extras == ("gpu",)


def test_rollback_reports_restore_when_restored_probe_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stackemic.tooling.toolbox import management

    def probe(plan, call):
        if call == 2:
            raise _probe_failure("console scripts differ from built wheel")
        if call == 3:
            raise _probe_failure("installed dependency missing or incompatible")

    state = _upgrade(tmp_path, monkeypatch, probe, recorded_extras=("gpu",))
    with pytest.raises(RuntimeError) as error:
        management.project_upgrade(state.project, "shop")

    message = str(error.value)
    assert message.startswith("Upgrade failed (Installed probe failed for")
    assert "console scripts differ from built wheel" in message
    assert "previous wheel restored; restored install not verified (" in message
    assert "installed dependency missing or incompatible" in message
    assert [plan.wheel for plan in state.probed] == [state.previous, state.fresh, state.previous]
    assert state.uv[1][4].endswith("[gpu]")


def test_rollback_reports_verified_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from stackemic.tooling.toolbox import management

    def probe(plan, call):
        if call == 2:
            raise _probe_failure("console scripts differ from built wheel")

    state = _upgrade(tmp_path, monkeypatch, probe)
    with pytest.raises(RuntimeError) as error:
        management.project_upgrade(state.project, "shop")
    assert str(error.value).endswith(
        "console scripts differ from built wheel.); previous wheel restored."
    )
