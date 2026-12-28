"""Unit tests for ``stackemic setup`` and ``stackemic update``. No real uv, npm, or code runs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.requirements import Requirement
from stackemic.tooling.cli import main
from stackemic.tooling.parser import build_parser
from stackemic.tooling.setup import bootstrap
from stackemic.tooling.setup.catalog import (
    ADAPTERS,
    EXTENSIONS,
    INCLUDED_ORBITS,
    INCLUDED_PLUGINS,
    PACKS,
    PLUGINS,
    RECOMMENDED_PACKS,
    apply_packs,
    pack_contents,
    packs_within,
)
from stackemic.tooling.setup.components import (
    COMPONENT_IDS,
    detect,
    parse_uv_tool_list,
    vscode_storage_dir,
)
from stackemic.tooling.setup.installers import (
    Context,
    Outcome,
    Sources,
    execute,
    resolve_vsix,
    unavailable_artifacts,
    uv_install_command,
    vsix_asset_name,
)
from stackemic.tooling.setup.plan import (
    Action,
    Mode,
    Selection,
    Step,
    Unavailable,
    build_plan,
    build_uninstall_plan,
    default_selection,
)
from stackemic.tooling.setup.probe import CommandResult
from stackemic.tooling.setup.release import current_version
from stackemic.tooling.setup.requirements import (
    NODE_RANGE,
    NPM_RANGE,
    VSCODE_MINIMUM,
    check_requirements,
)
from stackemic.tooling.setup.state import Before, capture, load_state
from stackemic.tooling.setup.ui import PlainUI, component_rows
from stackemic.tooling.terminal import NO_INPUT_VARIABLES

from packages.stackemic.tests.agent_sandbox import PROBE, exists_outside_application_folders

REPO = Path(__file__).resolve().parents[4]
TARGET = str(current_version())
BIN = "/fake/uv/bin"


def _name(requirement: str) -> tuple[str, str]:
    name, _, version = requirement.partition("==")
    return name.split("[", 1)[0], version


def _values(argv: list[str], flag: str) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv) if item == flag]


def receipt(
    requirements: list[str],
    *,
    find_links: tuple[str, ...] = (),
    python: str | None = None,
    options: str = "",
) -> str:
    """Return a ``uv-receipt.toml`` like the one uv writes."""
    entries = []
    for raw in requirements:
        parsed = Requirement(raw)
        parts = [f'name = "{parsed.name}"']
        if parsed.extras:
            parts.append("extras = [" + ", ".join(f'"{e}"' for e in sorted(parsed.extras)) + "]")
        if parsed.specifier:
            parts.append(f'specifier = "{parsed.specifier}"')
        entries.append("{ " + ", ".join(parts) + " }")
    text = "[tool]\nrequirements = [" + ", ".join(entries) + "]\n"
    if python:
        text += f'python = "{python}"\n'
    if find_links or options:
        text += "\n[tool.options]\n"
        if find_links:
            text += "find-links = [" + ", ".join(f'"{link}"' for link in find_links) + "]\n"
        text += options
    return text


class FakeMachine:
    """A machine with configurable tools. Install commands change its state."""

    system = "linux"
    machine = "x64"

    def __init__(
        self,
        *,
        uv: str | None = "uv 0.9.0",
        node: str | None = "v24.18.0",
        npm: str | None = "11.5.1",
        code: str | None = "1.116.0",
        python: str | None = "3.12",
        tools: dict[str, tuple[str, tuple[str, ...]]] | None = None,
        devtools: str | None = None,
        extension: str | None = None,
        fail: tuple[str, ...] = (),
        foreign: dict[str, str] | None = None,
        tool_root: Path | None = None,
        vscode_install: str | None = None,
    ) -> None:
        self.versions = {"uv": uv, "node": node, "npm": npm, "code": code}
        self._vscode_install = vscode_install
        self.python = python
        self.tools = dict(tools or {})
        self.devtools = devtools
        self.extension = extension
        self.fail = set(fail)
        self.foreign = dict(foreign or {})
        self.calls: list[list[str]] = []
        self.downloads: dict[str, bytes] = {}
        self.tool_root = tool_root
        for name, (version, extras) in self.tools.items():
            self._write_receipt(name, [f"{name}=={version}", *extras], [])

    def _write_receipt(self, name: str, requirements: list[str], links: list[str]) -> None:
        if self.tool_root is None:
            return
        folder = self.tool_root / name
        folder.mkdir(parents=True, exist_ok=True)
        text = receipt(requirements, find_links=tuple(links))
        (folder / "uv-receipt.toml").write_text(text, encoding="utf-8")

    def state(self) -> tuple:
        return (dict(self.tools), self.devtools, self.extension)

    def vscode_install(self) -> str | None:
        return self._vscode_install

    def which(self, name: str) -> str | None:
        if name in self.versions:
            return f"/usr/bin/{name}" if self.versions[name] else None
        if name == "python3":
            return "/usr/bin/python3" if self.python else None
        return self.foreign.get(name)

    def _tool_list(self) -> CommandResult:
        lines = []
        for name, (version, extras) in sorted(self.tools.items()):
            suffix = f" [with: {', '.join(extras)}]" if extras else ""
            lines.append(f"{name} v{version}{suffix}\n- {name}")
        return CommandResult(0, "\n".join(lines) + "\n")

    def run(self, argv, *, cwd=None, log=None, timeout=None) -> CommandResult:  # noqa: ANN001
        argv = list(argv)
        self.calls.append(argv)
        if argv[1:] == ["--version"]:
            version = self.versions.get(argv[0])
            return CommandResult(0, f"{version}\n") if version else CommandResult(127)
        if argv[0] == "python3":
            return CommandResult(0, f"{self.python}\n")
        if argv[:4] == ["uv", "tool", "list", "--show-with"]:
            return self._tool_list()
        if argv[:4] == ["uv", "tool", "dir", "--bin"]:
            return CommandResult(0, f"{BIN}\n")
        if argv[:3] == ["uv", "tool", "dir"]:
            return CommandResult(0, f"{self.tool_root or '/fake/uv/tools'}\n")
        if argv[:3] == ["uv", "build", "--all-packages"]:
            return (
                CommandResult(1, stderr="build broke") if "build" in self.fail else CommandResult(0)
            )
        if argv[:2] == ["uv", "build"]:
            broke = "build-path" in self.fail
            return CommandResult(1, stderr="path build broke") if broke else CommandResult(0)
        if argv[:3] == ["uv", "tool", "install"]:
            name, version = _name(argv[3])
            if name in self.fail:
                return CommandResult(1, stderr="install broke")
            extras = tuple(_values(argv, "--with"))
            self.tools[name] = (version, extras)
            self._write_receipt(name, [argv[3], *extras], _values(argv, "--find-links"))
            return CommandResult(0)
        if argv[:3] == ["uv", "tool", "uninstall"]:
            if f"uninstall:{argv[3]}" in self.fail or argv[3] not in self.tools:
                return CommandResult(2, stderr="uninstall broke")
            del self.tools[argv[3]]
            if self.tool_root is not None:
                (self.tool_root / argv[3] / "uv-receipt.toml").unlink(missing_ok=True)
                (self.tool_root / argv[3]).rmdir()
            return CommandResult(0)
        if argv[:2] == ["npm", "ls"]:
            dependencies = (
                {"@lunisticai/stackemic-devtools": {"version": self.devtools}}
                if self.devtools
                else {}
            )
            return CommandResult(0, json.dumps({"dependencies": dependencies}))
        if argv[:3] == ["npm", "install", "--global"]:
            if "devtools" in self.fail:
                return CommandResult(1)
            self.devtools = (
                argv[3].rpartition("@")[2] if argv[3].startswith("@lunisticai/") else TARGET
            )
            return CommandResult(0)
        if argv[:3] == ["npm", "uninstall", "--global"]:
            self.devtools = None
            return CommandResult(0)
        if argv[:2] == ["code", "--list-extensions"]:
            line = f"stackemic.stackemic@{self.extension}\n" if self.extension else ""
            return CommandResult(0, f"ms-python.python@2026.1.0\n{line}")
        if argv[:2] == ["code", "--install-extension"]:
            if "vscode" in self.fail:
                return CommandResult(1)
            stem = Path(argv[2]).name.removeprefix("stackemic-vscode-")
            self.extension = stem.split("-", 1)[0] if stem[:1].isdigit() else TARGET
            return CommandResult(0)
        if argv[:2] == ["code", "--uninstall-extension"]:
            self.extension = None
            return CommandResult(0)
        return CommandResult(1, stderr=f"unexpected {argv}")

    def download(self, url: str, destination: Path) -> None:
        if url not in self.downloads:
            raise OSError("404")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.downloads[url])


@pytest.fixture(autouse=True)
def _uv_bin_on_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Only the fake tools and the system folders: setmyvibe must never find a real coding
    # agent, or it would run that agent's own CLI.
    monkeypatch.setenv("PATH", os.pathsep.join([BIN, "/usr/bin", "/bin"]))
    monkeypatch.delenv(bootstrap.HANDOFF_ENV, raising=False)
    monkeypatch.setattr(PROBE, exists_outside_application_folders)
    # Never touch the real VS Code profile, agent files, or setmyvibe state: every path
    # resolves under tmp_path.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("VSCODE_PORTABLE", raising=False)
    # The suite may run inside an agent or CI: clear the variables that turn prompts off.
    for name in NO_INPUT_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def _environment(machine: FakeMachine):
    return detect(machine, check_requirements(machine))


def _context(machine: FakeMachine, tmp_path: Path, sources: Sources | None = None) -> Context:
    log = io.StringIO()
    return Context(machine, sources or Sources(), TARGET, tmp_path / "cache", log, "3.12")


# Requirements -------------------------------------------------------------------------


def test_requirements_report_found_versions() -> None:
    statuses = check_requirements(FakeMachine())
    assert {key: status.ok for key, status in statuses.items()} == {
        "uv": True,
        "node": True,
        "npm": True,
        "code": True,
        "server-python": True,
    }
    assert statuses["node"].found == "24.18.0"
    assert statuses["server-python"].found == "3.12"


def test_missing_and_out_of_range_requirements_warn_with_hints() -> None:
    statuses = check_requirements(FakeMachine(node=None, npm="10.9.0", code=None, python=None))
    assert statuses["node"].ok is False
    assert statuses["node"].detail == "not found on PATH"
    assert "nodejs.org" in statuses["node"].hint
    assert statuses["npm"].detail == f"10.9.0 found, >={NPM_RANGE[0]} <{NPM_RANGE[1]} required"
    assert "code.visualstudio.com" in statuses["code"].hint
    assert statuses["server-python"].ok is False


def test_unreadable_version_is_not_accepted() -> None:
    statuses = check_requirements(FakeMachine(node="unknown"))
    assert statuses["node"].ok is False
    assert statuses["node"].detail == "version cannot be read"


def test_every_component_stays_visible_when_requirements_are_missing() -> None:
    rows = component_rows(_environment(FakeMachine(node=None, npm=None, code=None)))
    assert [row.id for row in rows] == list(COMPONENT_IDS)
    status = {row.id: row.status for row in rows}
    assert status == {"cli": "ok", "mcp": "ok", "lsp": "ok", "devtools": "warn", "vscode": "warn"}
    devtools = next(row for row in rows if row.id == "devtools")
    assert any("nodejs.org" in hint for hint in devtools.hints)


def test_requirement_ranges_match_package_manifests() -> None:
    devtools = json.loads((REPO / "packages/apps/devtools/package.json").read_text())
    vscode = json.loads((REPO / "packages/apps/vscode/package.json").read_text())
    assert devtools["engines"]["node"] == f">={NODE_RANGE[0]} <{NODE_RANGE[1]}"
    assert devtools["engines"]["npm"] == f">={NPM_RANGE[0]} <{NPM_RANGE[1]}"
    assert vscode["engines"]["vscode"] == f">={VSCODE_MINIMUM}"


# Catalog ------------------------------------------------------------------------------


# Application packages under packages/plugins: no entry point, and they ship data files.
_APPLICATION_DISTRIBUTIONS = {"stackemic-push"}


def test_plugin_catalog_matches_workspace_distributions() -> None:
    root = tomllib.loads((REPO / "pyproject.toml").read_text())
    names = {
        tomllib.loads((REPO / member / "pyproject.toml").read_text())["project"]["name"]
        for member in root["tool"]["uv"]["workspace"]["members"]
    }
    base = tomllib.loads((REPO / "packages/distributions/stackemic/pyproject.toml").read_text())
    base_names = {item.split("=")[0] for item in base["project"]["dependencies"]}
    for entry in EXTENSIONS:
        assert entry.distribution in names
        assert entry.distribution not in base_names
    plugins = {
        name
        for name in names
        if name not in _APPLICATION_DISTRIBUTIONS
        and (REPO / "packages/plugins" / name.removeprefix("stackemic-").replace("-", "_")).is_dir()
    }
    adapters = {
        name
        for name in names
        if (REPO / "packages/adapters" / name.removeprefix("stackemic-").replace("-", "_")).is_dir()
    }
    assert plugins - base_names == {entry.distribution for entry in PLUGINS}
    assert adapters - base_names == {entry.distribution for entry in ADAPTERS}
    # Exhaustive: the plugins of the base distribution are listed as always included.
    assert plugins & base_names == {entry.distribution for entry in INCLUDED_PLUGINS}
    orbits = {f"stackemic-{path.parent.name}" for path in REPO.glob("packages/orbits/*/README.md")}
    assert orbits == {entry.distribution for entry in INCLUDED_ORBITS}
    assert orbits <= base_names


def test_packs_name_known_extensions_of_the_right_kind() -> None:
    kinds = {entry.id: entry.kind for entry in EXTENSIONS}
    for pack in PACKS:
        assert pack.contents
        assert all(kinds[name] == "adapter" for name in pack.adapters), pack.id
        assert all(kinds[name] == "plugin" for name in pack.plugins), pack.id
    assert RECOMMENDED_PACKS == ("web-api", "agents", "terminal")
    assert pack_contents(["web-api", "fastapi"]) == (("starlette", "fastapi", "swagger"), ())


def test_packs_within_and_apply_packs_keep_extensions_outside_packs() -> None:
    assert packs_within(["starlette", "swagger", "cli", "auth"]) == ("web-api", "terminal")
    # Deselect Web API, select Security; the installed fastmcp outside any full pack stays.
    after = apply_packs(
        ["starlette", "swagger", "cli", "fastmcp"],
        ["web-api", "terminal"],
        ["terminal", "security"],
    )
    assert after == (("cli", "fastmcp"), ("auth", "idempotency"))


# Detection ----------------------------------------------------------------------------


def test_uv_tool_list_parser_handles_specifiers_with_commas() -> None:
    tools = parse_uv_tool_list(
        "stackemic-core v0.3.0 [with: stackemic>=0.3, <0.4, stackemic-cli==0.3.0, "
        "stackemic_auth]\n- stackemic\nstackemic-mcp v0.3.0\n- stackemic-mcp\n"
    )
    assert tools["stackemic-core"].version == "0.3.0"
    assert tools["stackemic-core"].adapters == ("cli",)
    assert tools["stackemic-core"].plugins == ("auth",)
    assert tools["stackemic-mcp"].adapters == tools["stackemic-mcp"].plugins == ()


def test_detect_reads_uv_npm_and_vscode_state() -> None:
    machine = FakeMachine(
        tools={"stackemic-core": ("0.2.0", ("stackemic==0.2.0", "stackemic-cli==0.2.0"))},
        devtools="0.2.0",
        extension="0.2.0",
    )
    environment = _environment(machine)
    assert environment.installed["cli"].version == "0.2.0"
    assert environment.installed["cli"].adapters == ("cli",)
    assert environment.installed["cli"].plugins == ()
    assert environment.installed["devtools"].version == "0.2.0"
    assert environment.installed["vscode"].version == "0.2.0"
    assert environment.warnings == ()


def test_detect_skips_queries_for_missing_requirements() -> None:
    machine = FakeMachine(npm=None, code=None)
    _environment(machine)
    assert not any(call[0] in {"npm", "code"} and call[1] != "--version" for call in machine.calls)


def test_detect_warns_about_path_and_foreign_executables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin")
    machine = FakeMachine(foreign={"stackemic-mcp": "/opt/other/stackemic-mcp"})
    warnings = _environment(machine).warnings
    assert any(
        "not on PATH" in warning and "uv tool update-shell" in warning for warning in warnings
    )
    assert any("/opt/other/stackemic-mcp is not owned by uv" in warning for warning in warnings)


# Plan ---------------------------------------------------------------------------------


def _actions(plan) -> dict[str, Action]:  # noqa: ANN001
    return {step.component: step.action for step in plan.steps}


def test_setup_defaults_on_a_new_machine_select_the_recommended_tools() -> None:
    selection = default_selection(_environment(FakeMachine()), Mode.SETUP)
    assert selection == Selection(frozenset({"cli", "mcp", "devtools", "vscode"}))


def test_setup_defaults_pick_the_language_server_only_without_vscode() -> None:
    selection = default_selection(_environment(FakeMachine(code=None)), Mode.SETUP)
    assert selection.components == {"cli", "mcp", "lsp", "devtools"}


def test_setup_defaults_skip_components_with_missing_requirements() -> None:
    selection = default_selection(_environment(FakeMachine(node=None, python=None)), Mode.SETUP)
    assert "devtools" not in selection.components
    assert "vscode" not in selection.components
    assert "lsp" not in selection.components


def test_setup_defaults_keep_installed_components() -> None:
    machine = FakeMachine(
        node=None,
        tools={"stackemic-core": (TARGET, (f"stackemic=={TARGET}", "stackemic-auth==0.3.0"))},
        devtools="0.3.0",
    )
    selection = default_selection(_environment(machine), Mode.SETUP)
    assert "devtools" in selection.components


def test_update_defaults_are_the_installed_components_only() -> None:
    machine = FakeMachine(tools={"stackemic-mcp": ("0.1.0", ())})
    selection = default_selection(_environment(machine), Mode.UPDATE)
    assert selection == Selection(frozenset({"mcp"}))


def test_vscode_installed_outside_path_names_the_exact_fix() -> None:
    machine = FakeMachine(code=None, vscode_install="/usr/share/code/code")
    status = check_requirements(machine)["code"]
    assert not status.ok
    assert status.detail == "installed at /usr/share/code/code, but the code command is not on PATH"
    assert "Install 'code' command in PATH" in status.hint
    assert "code.visualstudio.com" not in status.hint
    missing = check_requirements(FakeMachine(code=None))["code"]
    assert missing.detail == "not found on PATH" and "code.visualstudio.com" in missing.hint


def test_system_probe_finds_vscode_through_setmyvibe_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.tooling import agents
    from stackemic.tooling.setup.probe import SystemProbe

    def detected(executable: str | None) -> tuple[agents.Agent, ...]:
        return (agents.Agent("copilot", "GitHub Copilot", True, True, None, (), executable),)

    probe = SystemProbe()
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(agents, "detect_agents", lambda: detected("/usr/share/code/code"))
    assert probe.vscode_install() == "/usr/share/code/code"
    monkeypatch.setattr(agents, "detect_agents", lambda: detected("/usr/local/bin/copilot"))
    assert probe.vscode_install() is None, "the Copilot CLI is not VS Code"
    monkeypatch.setattr(agents, "available", lambda: False)
    assert probe.vscode_install() is None
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/code")
    monkeypatch.setattr(agents, "available", lambda: True)
    assert probe.vscode_install() is None, "on PATH: the normal check applies"


def test_plan_installs_upgrades_keeps_skips_and_blocks() -> None:
    machine = FakeMachine(
        node=None,
        tools={
            "stackemic-core": (TARGET, (f"stackemic=={TARGET}",)),
            "stackemic-mcp": ("0.1.0", ()),
        },
    )
    selection = Selection(frozenset({"cli", "mcp", "devtools", "vscode"}))
    plan = build_plan(_environment(machine), selection, mode=Mode.SETUP, target=TARGET)
    assert [step.component for step in plan.steps] == list(COMPONENT_IDS)
    assert _actions(plan) == {
        "cli": Action.KEEP,
        "mcp": Action.UPGRADE,
        "lsp": Action.SKIP,
        "devtools": Action.BLOCKED,
        "vscode": Action.INSTALL,
    }
    devtools = next(step for step in plan.steps if step.component == "devtools")
    assert devtools.reason == "requires Node.js: not found on PATH"
    assert devtools.hints and "nodejs.org" in devtools.hints[0]
    mcp = next(step for step in plan.steps if step.component == "mcp")
    assert mcp.reason == "another release is installed"


def test_an_older_global_cli_with_extensions_becomes_the_plain_cli() -> None:
    machine = FakeMachine(
        tools={"stackemic-core": (TARGET, ("stackemic-cli==0.3.0", "stackemic-auth==0.3.0"))}
    )
    plan = build_plan(
        _environment(machine), Selection(frozenset({"cli"})), mode=Mode.SETUP, target=TARGET
    )
    cli = plan.steps[0]
    assert cli.action is Action.UPGRADE
    assert cli.reason == "removes adapters cli; plugins auth"
    assert (cli.adapters, cli.plugins) == ((), ())


def test_the_global_cli_installs_with_the_base_package_only(machine: FakeMachine) -> None:  # noqa: ANN001
    assert main(["setup", "--yes", "--only", "cli"]) == 0
    assert machine.tools["stackemic-core"][1] == (f"stackemic=={TARGET}",)


def test_update_skips_components_that_are_not_installed() -> None:
    machine = FakeMachine(tools={"stackemic-mcp": ("0.1.0", ())})
    environment = _environment(machine)
    selection = default_selection(environment, Mode.UPDATE)
    assert selection.components == {"mcp"}
    plan = build_plan(environment, selection, mode=Mode.UPDATE, target=TARGET)
    assert _actions(plan)["mcp"] is Action.UPGRADE
    assert {step.reason for step in plan.steps if step.component != "mcp"} == {"not installed"}


def test_missing_artifact_blocks_selected_component() -> None:
    plan = build_plan(
        _environment(FakeMachine()),
        Selection(frozenset({"cli", "vscode"})),
        mode=Mode.SETUP,
        target=TARGET,
        unavailable={"vscode": Unavailable("the checkout has no packaged VSIX", "pass --vsix")},
    )
    vscode = plan.steps[-1]
    assert vscode.action is Action.BLOCKED
    assert vscode.hints == ("pass --vsix",)


def test_checkout_artifacts_are_reported_when_missing(tmp_path: Path) -> None:
    missing = unavailable_artifacts(Sources(checkout=tmp_path))
    assert set(missing) == {"devtools", "vscode"}
    assert "--vsix" in missing["vscode"].hint
    vsix = tmp_path / "given.vsix"
    vsix.write_bytes(b"x")
    assert set(unavailable_artifacts(Sources(checkout=tmp_path, vsix=vsix))) == {"devtools"}
    assert unavailable_artifacts(Sources()) == {}


# Installers ---------------------------------------------------------------------------


def test_uv_commands_pin_the_exact_release(tmp_path: Path) -> None:
    context = _context(FakeMachine(), tmp_path, Sources(wheelhouse=tmp_path / "wheels"))
    cli = Step("cli", "Stackemic CLI", Action.INSTALL, TARGET)
    assert uv_install_command(cli, context) == [
        "uv",
        "tool",
        "install",
        f"stackemic-core[setup]=={TARGET}",
        "--with",
        f"stackemic=={TARGET}",
        "--find-links",
        str(tmp_path / "wheels"),
    ]
    lsp = Step("lsp", "Standalone language server", Action.INSTALL, TARGET)
    assert uv_install_command(lsp, _context(FakeMachine(), tmp_path)) == [
        "uv",
        "tool",
        "install",
        f"stackemic-lsp=={TARGET}",
    ]


def test_wheels_built_from_the_checkout_are_installed_again(tmp_path: Path) -> None:
    """A checkout build keeps the version number, so uv's cache can hold an older wheel with
    the same name: every wheel of the wheelhouse is installed again."""
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for name in (
        f"stackemic_core-{TARGET}-py3-none-any.whl",
        f"stackemic-{TARGET}-py3-none-any.whl",
        "setmyvibe-0.1.0-py3-none-any.whl",
        "not-a-wheel.txt",
    ):
        (wheels / name).write_bytes(b"x")
    context = _context(FakeMachine(), tmp_path, Sources(wheelhouse=wheels))
    cli = Step("cli", "Stackemic CLI", Action.INSTALL, TARGET)
    command = uv_install_command(cli, context)
    assert command[command.index("--find-links") :] == [
        "--find-links",
        str(wheels),
        "--reinstall-package",
        "setmyvibe",
        "--reinstall-package",
        "stackemic",
        "--reinstall-package",
        "stackemic-core",
    ]


def test_vsix_asset_name_matches_release_workflow() -> None:
    assert vsix_asset_name("0.3.0", "darwin", "arm64", "3.12") == (
        "stackemic-vscode-0.3.0-darwin-arm64-py3.12.vsix"
    )
    verifier = (REPO / "tools/verify_vscode_vsix.py").read_text()
    assert (
        "stackemic-vscode-{version}-{target['os']}-{target['architecture']}-py{target['python']}.vsix"
        in verifier
    )


def _release_vsix(machine: FakeMachine, payload: bytes, digest: str | None = None) -> str:
    name = vsix_asset_name(TARGET, "linux", "x64", "3.12")
    url = f"https://github.com/LunisticAi/Stackemic/releases/download/v{TARGET}/{name}"
    machine.downloads[url] = payload
    value = digest or hashlib.sha256(payload).hexdigest()
    machine.downloads[f"{url}.sha256"] = f"{value}  {name}\n".encode()
    return url


def test_release_vsix_is_downloaded_and_digest_checked(tmp_path: Path) -> None:
    machine = FakeMachine()
    _release_vsix(machine, b"vsix bytes")
    path = resolve_vsix(_context(machine, tmp_path))
    assert path.read_bytes() == b"vsix bytes"


def test_release_vsix_digest_mismatch_fails(tmp_path: Path) -> None:
    machine = FakeMachine()
    _release_vsix(machine, b"vsix bytes", digest="0" * 64)
    with pytest.raises(ValueError, match="digest mismatch"):
        resolve_vsix(_context(machine, tmp_path))


def test_release_vsix_download_failure_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot download"):
        resolve_vsix(_context(FakeMachine(), tmp_path))


def test_given_vsix_without_digest_is_accepted(tmp_path: Path) -> None:
    vsix = tmp_path / "local.vsix"
    vsix.write_bytes(b"local")
    context = _context(FakeMachine(), tmp_path, Sources(vsix=vsix))
    assert resolve_vsix(context) == vsix
    (tmp_path / "local.vsix.sha256").write_text("f" * 64)
    with pytest.raises(ValueError, match="digest mismatch"):
        resolve_vsix(context)


def test_execute_continues_after_a_failure_and_verifies(tmp_path: Path) -> None:
    machine = FakeMachine(fail=("stackemic-mcp",))
    _release_vsix(machine, b"vsix")
    environment = _environment(machine)
    plan = build_plan(
        environment,
        Selection(frozenset({"cli", "mcp", "vscode"})),
        mode=Mode.SETUP,
        target=TARGET,
    )
    results = execute(plan, _context(machine, tmp_path), lambda: _environment(machine))
    outcome = {result.component: result.outcome for result in results}
    assert outcome == {
        "cli": Outcome.DONE,
        "mcp": Outcome.FAILED,
        "lsp": Outcome.SKIPPED,
        "devtools": Outcome.SKIPPED,
        "vscode": Outcome.DONE,
    }
    assert machine.tools["stackemic-core"][1] == (f"stackemic=={TARGET}",)


def test_execute_reports_verification_mismatch(tmp_path: Path) -> None:
    machine = FakeMachine()
    plan = build_plan(
        _environment(machine), Selection(frozenset({"cli"})), mode=Mode.SETUP, target=TARGET
    )

    def stale_detection():  # noqa: ANN202
        machine.tools["stackemic-core"] = ("0.0.1", ())
        return _environment(machine)

    results = execute(plan, _context(machine, tmp_path), stale_detection)
    assert results[0].outcome is Outcome.FAILED
    assert results[0].detail == f"version 0.0.1 found after installation, {TARGET} expected"


def test_wheelhouse_build_failure_fails_every_runnable_step(tmp_path: Path) -> None:
    machine = FakeMachine(fail=("build",))
    sources = Sources(checkout=tmp_path, wheelhouse=tmp_path / "wheels")
    plan = build_plan(
        _environment(machine), Selection(frozenset({"cli", "mcp"})), mode=Mode.SETUP, target=TARGET
    )
    results = execute(plan, _context(machine, tmp_path, sources), lambda: _environment(machine))
    assert [result.outcome for result in results[:2]] == [Outcome.FAILED, Outcome.FAILED]
    assert "uv build failed" in results[0].detail
    assert not any(call[:3] == ["uv", "tool", "install"] for call in machine.calls)


def _checkout_with_path_source(tmp_path: Path, path: str) -> Path:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text(
        "[tool.uv.sources]\n"
        "stackemic-core = { workspace = true }\n"
        f'setmyvibe = {{ path = "{path}", editable = true }}\n'
    )
    return checkout


def test_wheelhouse_also_builds_the_path_sources_of_the_checkout(tmp_path: Path) -> None:
    """A dependency from a local path is in no registry: the wheel folder must hold it."""
    from stackemic.tooling.setup.installers import build_wheelhouse

    checkout = _checkout_with_path_source(tmp_path, "../setmyvibe")
    (tmp_path / "setmyvibe").mkdir()
    machine = FakeMachine()
    wheels = tmp_path / "wheels"
    context = _context(machine, tmp_path, Sources(checkout=checkout, wheelhouse=wheels))
    assert build_wheelhouse(context) is None
    assert machine.calls[-1] == [
        "uv",
        "build",
        str(tmp_path / "setmyvibe"),
        "--wheel",
        "--out-dir",
        str(wheels),
    ]


def test_wheelhouse_fails_on_a_missing_or_broken_path_source(tmp_path: Path) -> None:
    from stackemic.tooling.setup.installers import build_wheelhouse

    checkout = _checkout_with_path_source(tmp_path, "../absent")
    context = _context(FakeMachine(), tmp_path, Sources(checkout=checkout, wheelhouse=tmp_path))
    failure = build_wheelhouse(context)
    assert failure is not None and "setmyvibe" in failure.detail and "absent" in failure.detail

    (tmp_path / "absent").mkdir()
    machine = FakeMachine(fail=("build-path",))
    context = _context(machine, tmp_path, Sources(checkout=checkout, wheelhouse=tmp_path))
    failure = build_wheelhouse(context)
    assert failure is not None and "uv build failed" in failure.detail


# Handoff ------------------------------------------------------------------------------


class _UvxMachine(FakeMachine):
    def which(self, name: str) -> str | None:
        return "/usr/bin/uvx" if name == "uvx" else super().which(name)


def test_update_hands_off_to_latest_release(monkeypatch: pytest.MonkeyPatch) -> None:
    command = bootstrap.handoff_command(
        _UvxMachine(), command="update", arguments=["--yes"], interactive=False, from_checkout=False
    )
    assert command == [
        "uvx",
        "--quiet",
        "--isolated",
        "--from",
        "stackemic-core[setup]@latest",
        "stackemic",
        "update",
        "--yes",
    ]
    monkeypatch.setenv(bootstrap.HANDOFF_ENV, "1")
    assert (
        bootstrap.handoff_command(
            _UvxMachine(), command="update", arguments=[], interactive=False, from_checkout=False
        )
        is None
    )


def test_setup_hands_off_without_rich_or_from_tool_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinned = [
        "uvx",
        "--quiet",
        "--isolated",
        "--from",
        f"stackemic-core[setup]=={TARGET}",
        "stackemic",
        "setup",
    ]
    monkeypatch.setattr(bootstrap, "has_rich_ui", lambda: False)
    assert (
        bootstrap.handoff_command(
            _UvxMachine(), command="setup", arguments=[], interactive=True, from_checkout=False
        )
        == pinned
    )
    assert (
        bootstrap.handoff_command(
            _UvxMachine(), command="setup", arguments=[], interactive=False, from_checkout=False
        )
        is None
    )
    monkeypatch.setattr(bootstrap, "_runs_from_tool_environment", lambda probe: True)
    assert (
        bootstrap.handoff_command(
            _UvxMachine(), command="setup", arguments=[], interactive=False, from_checkout=False
        )
        == pinned
    )
    assert (
        bootstrap.handoff_command(
            _UvxMachine(), command="setup", arguments=[], interactive=False, from_checkout=True
        )
        is None
    )
    assert (
        bootstrap.handoff_command(
            FakeMachine(), command="setup", arguments=[], interactive=False, from_checkout=False
        )
        is None
    )


# Command line -------------------------------------------------------------------------


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeMachine:
    # The apps of the developer's machine stay out of these tests.
    monkeypatch.setattr(
        "stackemic.tooling.toolbox.management.installed_applications", lambda interface=None: ()
    )
    fake = FakeMachine(tool_root=tmp_path / "tools")
    monkeypatch.setattr("stackemic.tooling.commands.setup.SystemProbe", lambda: fake)
    monkeypatch.setattr("stackemic.tooling.commands.setup._cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(
        "stackemic.tooling.commands.setup._log_path",
        lambda mode: tmp_path / "logs" / f"{mode.value}-now.log",
    )
    monkeypatch.setattr(
        "stackemic.tooling.commands.setup._state_path",
        lambda: tmp_path / "data" / "setup" / "state.json",
    )
    return fake


def test_parser_exposes_setup_and_update_options() -> None:
    for command in ("setup", "update"):
        args = build_parser().parse_args(
            [command, "--yes", "--only", "cli,vscode", "--skip", "lsp"]
        )
        assert args.only == ["cli", "vscode"]
        assert args.skip == ["lsp"]


@pytest.mark.parametrize("command", ["setup", "update"])
@pytest.mark.parametrize("flag", ["--packs", "--adapters", "--plugins", "--features"])
def test_setup_offers_no_adapters_or_plugins(command: str, flag: str) -> None:
    """Adapters and plugins belong to each project (stackemic init), not to the global CLI."""
    with pytest.raises(SystemExit):
        build_parser().parse_args([command, flag, "cli"])


def test_parser_rejects_unknown_component(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(["setup", "--only", "cursor"])
    assert raised.value.code == 2
    assert "unknown value cursor" in capsys.readouterr().err


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.strip() == f"stackemic {TARGET}"


def test_setup_json_installs_and_reports(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    code = main(["setup", "--yes", "--json", "--only", "cli,mcp"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["exit_code"] == 0
    assert {item["component"]: item["outcome"] for item in payload["results"]} == {
        "cli": "done",
        "mcp": "done",
        "lsp": "skipped",
        "devtools": "skipped",
        "vscode": "skipped",
    }
    assert machine.tools["stackemic-mcp"][0] == TARGET


def test_setup_blocked_component_exits_one(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    machine.versions["node"] = None
    code = main(["setup", "--yes", "--only", "cli,devtools"])
    output = capsys.readouterr().out
    assert code == 1
    assert "devtools  blocked" in output
    assert "nodejs.org" in output
    assert "stackemic-core" in machine.tools


def test_setup_without_uv_stops_before_changes(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    machine.versions["uv"] = None
    assert main(["setup", "--yes"]) == 2
    assert "astral.sh/uv" in capsys.readouterr().out
    assert machine.tools == {}


def test_dry_run_changes_nothing(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    assert main(["setup", "--dry-run", "--only", "cli,mcp"]) == 0
    assert "install" in capsys.readouterr().out
    assert not any(call[:3] == ["uv", "tool", "install"] for call in machine.calls)


def test_non_interactive_setup_requires_yes(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:  # noqa: ANN001
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["setup"]) == 2
    assert "Pass --yes" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["setup", "update", "uninstall"])
@pytest.mark.parametrize("variable", ["CI", "STACKEMIC_NO_INPUT", "CLAUDECODE"])
def test_terminal_with_no_input_variable_never_prompts(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, capsys, command: str, variable: str
) -> None:  # noqa: ANN001
    monkeypatch.setenv(variable, "1")
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail(f"prompted: {prompt}"))
    assert main([command]) == 2
    assert f"{variable} is set" in capsys.readouterr().err
    assert machine.calls == []


@pytest.mark.parametrize("command", ["setup", "update", "uninstall"])
def test_json_without_yes_writes_a_json_error(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, capsys, command: str
) -> None:  # noqa: ANN001
    monkeypatch.setattr(sys, "stdin", _Tty())
    assert main([command, "--json"]) == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["exit_code"] == 2
    assert payload["mode"] == command
    assert "--json" in payload["error"] and "--yes" in payload["error"]
    assert "--yes" in captured.err
    assert machine.calls == []


def test_json_reports_no_error_on_success(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    assert main(["setup", "--dry-run", "--json", "--only", "cli"]) == 0
    assert json.loads(capsys.readouterr().out)["error"] is None


def test_json_reports_a_bad_source_as_error(machine: FakeMachine, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    assert main(["setup", "--yes", "--json", "--source", str(tmp_path)]) == 2
    assert "not a Stackemic checkout" in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize(
    "answers",
    [[], ["cli"]],
    ids=["at-components", "at-plan"],
)
def test_plain_prompt_end_of_input_cancels(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, answers: list[str]
) -> None:
    pending = iter(answers)

    def answer(prompt: str) -> str:
        for value in pending:
            return value
        raise EOFError

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    assert main(["setup"]) == 2
    output = sys.stdout.getvalue()
    assert "Input ended" in output
    assert "Setup cancelled. Nothing was installed." in output
    assert "The stackemic command is not installed yet" in output
    assert machine.tools == {}


def test_plain_confirm_end_of_input_cancels(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter(["cli", "-"])

    def answer(prompt: str) -> str:
        for value in answers:
            return value
        raise EOFError

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    assert main(["setup"]) == 2
    assert "Input ended" in sys.stdout.getvalue()
    assert machine.tools == {}


def test_rich_prompt_end_of_input_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    from rich.console import Console
    from stackemic.tooling.setup import ui_rich

    class _Question:
        def __init__(self, error: BaseException) -> None:
            self.error = error
            self.application = type("App", (), {"key_bindings": None})()

        def unsafe_ask(self) -> object:
            raise self.error

    console = Console(record=True, width=120)
    ui = ui_rich.RichUI(console)
    environment = _environment(FakeMachine())
    for error in (EOFError(), KeyboardInterrupt()):
        monkeypatch.setattr(ui_rich.questionary, "checkbox", lambda *a, e=error, **k: _Question(e))
        monkeypatch.setattr(ui_rich.questionary, "select", lambda *a, e=error, **k: _Question(e))
        assert ui.choose_components(environment, Selection(frozenset({"cli"})), Mode.SETUP) is None
        assert ui.decide("Set up", "1 component") == "cancel"
    assert console.export_text().count("Input ended") == 2


def test_update_upgrades_installed_components_only(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    machine.tools = {"stackemic-core": ("0.1.0", ("stackemic-auth==0.1.0",))}
    machine.extension = "0.1.0"
    _release_vsix(machine, b"vsix")
    assert main(["update", "--yes"]) == 0
    # The global CLI is the plain CLI: an older plugin is not carried to the new release.
    assert machine.tools["stackemic-core"] == (TARGET, (f"stackemic=={TARGET}",))
    assert machine.extension == TARGET
    assert "stackemic-mcp" not in machine.tools
    assert "Restart VS Code" in capsys.readouterr().out


def test_bad_source_is_rejected(machine: FakeMachine, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    assert main(["setup", "--yes", "--source", str(tmp_path)]) == 2
    assert "not a Stackemic checkout" in capsys.readouterr().err


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _answer_with(monkeypatch: pytest.MonkeyPatch, answers: list[str], on: dict | None = None):
    """Feed plain prompts. ``on`` maps an answer to a callback that runs before it is given."""
    pending = iter(answers)
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        value = next(pending)
        if on and value in on:
            on[value]()
        return value

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    return prompts


def test_plain_wizard_asks_first_then_shows_the_plan(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = _answer_with(monkeypatch, ["cli,mcp", "y"])
    assert main(["setup"]) == 0
    output = sys.stdout.getvalue()
    order = [
        "Step 1 of 3: Components",
        "Step 2 of 3: Plan",
        "Plan:",
        "Step 3 of 3: Install",
        "Summary:",
    ]
    positions = [output.index(text) for text in order]
    assert positions == sorted(positions)
    assert "Plan:" not in output[: output.index("Step 2 of 3")]
    assert [prompt.split(" ", 1)[0] for prompt in prompts] == ["Components", "Install?"]
    assert "Packs" not in output and "adapters:" not in output
    assert set(machine.tools) == {"stackemic-core", "stackemic-mcp"}


def test_plain_wizard_rechecks_at_the_plan_then_installs(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.versions["node"] = None

    def install_node() -> None:
        machine.versions["node"] = "v24.18.0"

    _answer_with(monkeypatch, ["cli,devtools", "r", "y"], on={"r": install_node})
    assert main(["setup"]) == 0
    output = sys.stdout.getvalue()
    first, second = output.split("Step 2 of 3: Plan")[1:3]
    assert "devtools  blocked" in first
    assert "devtools  install" in second
    assert "Checking your machine" in output


def test_plain_wizard_first_step_has_no_back(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = _answer_with(monkeypatch, ["<", "q"])
    assert main(["setup"]) == 2
    assert "< to go back" not in prompts[0]
    assert sys.stdout.getvalue().count("Step 1 of 3: Components") == 1


def test_plain_wizard_uninstall_goes_back_from_the_plan(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answer_with(monkeypatch, ["", "b", "", "n"])
    assert main(["uninstall"]) == 2
    assert sys.stdout.getvalue().count("Step 1 of 3: Components") == 2


def test_plain_wizard_back_returns_to_the_components(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = _answer_with(monkeypatch, ["cli,devtools", "b", "", "y"])
    assert main(["setup"]) == 0
    output = sys.stdout.getvalue()
    assert output.count("Step 1 of 3: Components") == 2
    # The components prompt keeps the first answer as its default.
    assert "[cli,devtools]" in prompts[2]
    assert set(machine.tools) == {"stackemic-core"}


def test_plain_wizard_for_uninstall_has_three_steps(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = _answer_with(monkeypatch, ["", "n"])
    assert main(["uninstall"]) == 2
    output = sys.stdout.getvalue()
    assert "Step 1 of 3: Components" in output and "Step 2 of 3: Plan" in output
    assert "Packs" not in output
    assert "Uninstall cancelled. Nothing was removed." in output
    assert prompts[-1].startswith("Finish?")


def test_plain_wizard_dry_run_shows_the_plan_without_asking_to_run(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = _answer_with(monkeypatch, ["cli"])
    assert main(["setup", "--dry-run"]) == 0
    assert "Step 2 of 3: Plan" in sys.stdout.getvalue()
    assert len(prompts) == 1
    assert machine.tools == {}


def test_update_cancel_says_nothing_changed(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.tools = {"stackemic-core": ("0.1.0", ())}
    _answer_with(monkeypatch, ["q"])
    assert main(["update"]) == 2
    output = sys.stdout.getvalue()
    assert "Update cancelled. Nothing was changed." in output
    assert "not installed yet" not in output


def test_non_interactive_run_prints_only_the_plan(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    assert main(["setup", "--dry-run", "--only", "cli"]) == 0
    output = capsys.readouterr().out
    assert "Plan:" in output
    assert "Step " not in output
    assert "Stackemic CLI (installed" not in output and "  cli       ok" not in output


def test_plain_interactive_cancel_changes_nothing(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt: "q")
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    assert main(["setup"]) == 2
    assert machine.tools == {}


def test_rich_interface_renders_plan_and_summary(tmp_path: Path) -> None:
    from rich.console import Console
    from stackemic.tooling.setup.ui_rich import RichUI

    machine = FakeMachine(node=None)
    environment = _environment(machine)
    plan = build_plan(
        environment,
        Selection(frozenset({"cli", "devtools"})),
        mode=Mode.SETUP,
        target=TARGET,
    )
    console = Console(record=True, width=160)
    ui = RichUI(console)
    ui.header(Mode.SETUP, TARGET)
    ui.step(3, 4, "Plan")
    ui.plan(plan)
    results = execute(plan, _context(machine, tmp_path), lambda: _environment(machine))
    ui.summary(plan, results, tmp_path / "setup.log")
    text = console.export_text()
    assert "Stackemic setup" in text
    assert "Step 3 of 4" in text
    assert "blocked" in text
    assert "nodejs.org" in text
    assert "stackemic init my-app" in text


def test_plain_interface_lists_hints_for_blocked_steps() -> None:
    machine = FakeMachine(code=None)
    plan = build_plan(
        _environment(machine),
        Selection(frozenset({"cli", "vscode"})),
        mode=Mode.SETUP,
        target=TARGET,
    )
    stream = io.StringIO()
    PlainUI(stream).plan(plan)
    assert "vscode    blocked" in stream.getvalue()
    assert "code.visualstudio.com" in stream.getvalue()


# Uninstall: state record ----------------------------------------------------------------


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_capture_turns_the_uv_receipt_into_a_restore_command(tmp_path: Path) -> None:
    links = tmp_path / "wheels"
    links.mkdir()
    machine = FakeMachine(
        tool_root=tmp_path / "tools",
        tools={"stackemic-core": ("0.1.0", ("stackemic==0.1.0", "stackemic-auth==0.1.0"))},
    )
    _write(
        tmp_path / "tools/stackemic-core/uv-receipt.toml",
        receipt(
            ["stackemic-core[setup]==0.1.0", "stackemic==0.1.0", "stackemic-auth==0.1.0"],
            find_links=(links.as_uri(),),
            python="3.12",
            options='extra-index-url = ["https://example.test/simple"]\n',
        ),
    )
    before = capture(machine, _environment(machine), "cli")
    assert before == Before(
        version="0.1.0",
        plugins=("auth",),
        restore=(
            "uv",
            "tool",
            "install",
            "stackemic-core[setup]==0.1.0",
            "--with",
            "stackemic==0.1.0",
            "--with",
            "stackemic-auth==0.1.0",
            "--python",
            "3.12",
            "--find-links",
            links.as_uri(),
            "--index",
            "https://example.test/simple",
        ),
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (receipt(["stackemic-mcp==0.1.0"], options='exclude-newer = "2026-01-01"\n'), "option"),
        (receipt(["stackemic-mcp==0.1.0"], find_links=("file:///missing/wheels",)), "missing"),
        ('[tool]\nrequirements = [{ name = "stackemic-mcp", git = "https://x.test/r" }]\n', "git"),
        (
            '[tool]\nrequirements = [{ name = "stackemic-mcp", directory = "/missing/src" }]\n',
            "missing",
        ),
    ],
)
def test_capture_refuses_receipts_it_cannot_restore(
    tmp_path: Path, text: str, problem: str
) -> None:
    machine = FakeMachine(tool_root=tmp_path / "tools", tools={"stackemic-mcp": ("0.1.0", ())})
    _write(tmp_path / "tools/stackemic-mcp/uv-receipt.toml", text)
    before = capture(machine, _environment(machine), "mcp")
    assert before.version == "0.1.0"
    assert before.restore == ()
    assert problem in before.problem


def test_capture_restores_a_local_directory_source(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    machine = FakeMachine(tool_root=tmp_path / "tools", tools={"stackemic-mcp": ("0.1.0", ())})
    _write(
        tmp_path / "tools/stackemic-mcp/uv-receipt.toml",
        f'[tool]\nrequirements = [{{ name = "stackemic-mcp", directory = "{source.as_posix()}", '
        "editable = true }]\n",
    )
    before = capture(machine, _environment(machine), "mcp")
    assert before.restore == ("uv", "tool", "install", "--editable", str(source))


def test_capture_of_absent_components_and_vscode_storage(tmp_path: Path) -> None:
    machine = FakeMachine(tool_root=tmp_path / "tools", devtools="0.1.0", extension="0.1.0")
    environment = _environment(machine)
    assert capture(machine, environment, "mcp") == Before()
    assert capture(machine, environment, "devtools").restore == (
        "npm",
        "install",
        "--global",
        "@lunisticai/stackemic-devtools@0.1.0",
    )
    assert capture(machine, environment, "vscode") == Before(version="0.1.0", storage=False)
    vscode_storage_dir("linux").mkdir(parents=True)
    assert capture(machine, environment, "vscode").storage is True
    assert vscode_storage_dir("linux") == (
        tmp_path / "config/Code/User/globalStorage/stackemic.stackemic"
    )


def test_vscode_storage_dir_per_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    assert vscode_storage_dir("win32") == (
        tmp_path / "roaming/Code/User/globalStorage/stackemic.stackemic"
    )
    assert vscode_storage_dir("darwin") == (
        tmp_path / "home/Library/Application Support/Code/User/globalStorage/stackemic.stackemic"
    )
    monkeypatch.setenv("VSCODE_PORTABLE", str(tmp_path / "portable"))
    assert vscode_storage_dir("linux") == (
        tmp_path / "portable/user-data/User/globalStorage/stackemic.stackemic"
    )


def test_npm_folder_install_is_not_restorable() -> None:
    machine = FakeMachine()
    machine.devtools = "0.1.0"
    environment = _environment(machine)
    found = environment.installed["devtools"]
    environment.installed["devtools"] = type(found)(found.version, source="file:/src/devtools")
    before = capture(machine, environment, "devtools")
    assert before.restore == ()
    assert "local folder" in before.problem


# Uninstall: plan ----------------------------------------------------------------------


def test_uninstall_plan_reverses_only_recorded_components() -> None:
    machine = FakeMachine(
        tools={
            "stackemic-core": (TARGET, ()),
            "stackemic-mcp": (TARGET, ()),
            "stackemic-lsp": (TARGET, ()),
        },
        extension=TARGET,
    )
    records = {
        "cli": Before(),
        "mcp": Before(version="0.1.0", restore=("uv", "tool", "install", "stackemic-mcp==0.1.0")),
        "lsp": Before(version="0.1.0", problem="the receipt uses a git source"),
        "devtools": Before(),
    }
    plan = build_uninstall_plan(_environment(machine), records, Selection(frozenset(COMPONENT_IDS)))
    assert [step.component for step in plan.steps] == list(reversed(COMPONENT_IDS))
    assert _actions(plan) == {
        "cli": Action.REMOVE,
        "mcp": Action.RESTORE,
        "lsp": Action.BLOCKED,
        "devtools": Action.KEEP,
        "vscode": Action.SKIP,
    }
    steps = {step.component: step for step in plan.steps}
    assert steps["mcp"].target == "0.1.0"
    assert steps["cli"].target == ""
    assert "git source" in steps["lsp"].reason
    assert "uv tool uninstall stackemic-lsp" in steps["lsp"].hints[0]
    assert steps["vscode"].reason == "not installed by setup"


def test_uninstall_plan_requirements_depend_on_the_action() -> None:
    machine = FakeMachine(python=None, extension=TARGET, tools={"stackemic-mcp": (TARGET, ())})
    environment = _environment(machine)
    remove = build_uninstall_plan(
        environment, {"vscode": Before()}, Selection(frozenset({"vscode"}))
    )
    assert _actions(remove)["vscode"] is Action.REMOVE
    restore = build_uninstall_plan(
        environment, {"vscode": Before(version="0.1.0")}, Selection(frozenset({"vscode"}))
    )
    assert _actions(restore)["vscode"] is Action.BLOCKED
    unselected = build_uninstall_plan(environment, {"mcp": Before()}, Selection(frozenset()))
    assert _actions(unselected)["mcp"] is Action.SKIP


# Uninstall: command line --------------------------------------------------------------


def _state_file(tmp_path: Path) -> Path:
    return tmp_path / "data/setup/state.json"


def test_setup_records_state_before_its_first_change_only(
    machine: FakeMachine, tmp_path: Path
) -> None:  # noqa: ANN001
    machine.tools = {"stackemic-mcp": ("0.1.0", ())}
    machine._write_receipt("stackemic-mcp", ["stackemic-mcp==0.1.0"], [])
    assert main(["setup", "--yes", "--only", "cli,mcp"]) == 0
    assert main(["setup", "--yes", "--only", "cli,mcp"]) == 0
    state = load_state(_state_file(tmp_path))
    assert set(state.components) == {"cli", "mcp"}
    assert state.components["cli"] == Before()
    assert state.components["mcp"].version == "0.1.0"
    assert state.components["mcp"].restore == ("uv", "tool", "install", "stackemic-mcp==0.1.0")


def test_setup_that_changes_nothing_records_nothing(machine: FakeMachine, tmp_path: Path) -> None:
    machine.fail = {"stackemic-mcp"}
    assert main(["setup", "--yes", "--only", "cli,mcp"]) == 1
    assert set(load_state(_state_file(tmp_path)).components) == {"cli"}


def test_uninstall_returns_the_machine_to_its_state_before_setup(
    machine: FakeMachine, tmp_path: Path, capsys
) -> None:  # noqa: ANN001
    machine.tools = {"stackemic-mcp": ("0.1.0", ()), "stackemic-lsp": (TARGET, ())}
    machine._write_receipt("stackemic-mcp", ["stackemic-mcp==0.1.0"], [])
    machine._write_receipt("stackemic-lsp", [f"stackemic-lsp=={TARGET}"], [])
    machine.devtools = "0.1.0"
    before = machine.state()
    _release_vsix(machine, b"vsix")
    old = _write(tmp_path / "logs/setup-20260101-000000.log", "old")
    unrelated = _write(tmp_path / "logs/notes.txt", "keep")
    assert main(["setup", "--yes", "--only", "cli,mcp,lsp,devtools,vscode"]) == 0
    vscode_storage_dir("linux").mkdir(parents=True)  # the extension created its server venv
    assert (tmp_path / "cache").exists()
    capsys.readouterr()

    code = main(["uninstall", "--yes", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0, payload
    assert {item["component"]: item["outcome"] for item in payload["results"]} == {
        "vscode": "done",
        "devtools": "done",
        "lsp": "skipped",
        "mcp": "done",
        "cli": "done",
    }
    assert payload["state"] == []
    assert machine.state() == before
    assert not vscode_storage_dir("linux").exists()
    assert not _state_file(tmp_path).exists()
    assert not (tmp_path / "data").exists()
    assert not (tmp_path / "cache").exists()
    assert not old.exists()
    assert unrelated.exists()
    assert (tmp_path / "logs/uninstall-now.log").exists()
    removals = [
        call
        for call in machine.calls
        if "uninstall" in call[2:3] or "--uninstall-extension" in call
    ]
    assert removals[-1] == ["uv", "tool", "uninstall", "stackemic-core"]


def test_uninstall_keeps_vscode_storage_that_existed_before_setup(
    machine: FakeMachine, tmp_path: Path
) -> None:  # noqa: ANN001
    _release_vsix(machine, b"vsix")
    storage = vscode_storage_dir("linux")
    _write(storage / "keep.json", "{}")
    assert main(["setup", "--yes", "--only", "cli,vscode"]) == 0
    assert main(["uninstall", "--yes"]) == 0
    assert machine.extension is None
    assert (storage / "keep.json").exists()


def test_uninstall_failure_keeps_the_record_and_the_cache(
    machine: FakeMachine, tmp_path: Path, capsys
) -> None:  # noqa: ANN001
    assert main(["setup", "--yes", "--only", "cli,mcp"]) == 0
    machine.fail = {"uninstall:stackemic-mcp"}
    (tmp_path / "cache").mkdir(exist_ok=True)
    capsys.readouterr()
    assert main(["uninstall", "--yes", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == ["mcp"]
    assert "stackemic-core" not in machine.tools
    assert set(load_state(_state_file(tmp_path)).components) == {"mcp"}
    assert (tmp_path / "cache").exists()


def test_uninstall_only_and_skip_select_records(machine: FakeMachine, tmp_path: Path) -> None:
    assert main(["setup", "--yes", "--only", "cli,mcp"]) == 0
    assert main(["uninstall", "--yes", "--skip", "cli"]) == 0
    assert "stackemic-mcp" not in machine.tools
    assert "stackemic-core" in machine.tools
    assert set(load_state(_state_file(tmp_path)).components) == {"cli"}


def test_uninstall_without_a_record_changes_nothing(machine: FakeMachine, capsys) -> None:  # noqa: ANN001
    machine.tools = {"stackemic-mcp": (TARGET, ())}
    assert main(["uninstall", "--yes"]) == 0
    assert machine.tools == {"stackemic-mcp": (TARGET, ())}
    assert "not installed by setup" in capsys.readouterr().out


def test_unreadable_state_stops_before_changes(
    machine: FakeMachine, tmp_path: Path, capsys
) -> None:  # noqa: ANN001
    _write(_state_file(tmp_path), "{broken")
    assert main(["uninstall", "--yes"]) == 2
    assert "cannot read the setup state" in capsys.readouterr().err
    assert main(["setup", "--yes"]) == 2
    assert machine.tools == {}


def test_uninstall_dry_run_changes_nothing(machine: FakeMachine, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    assert main(["setup", "--yes", "--only", "cli"]) == 0
    capsys.readouterr()
    assert main(["uninstall", "--dry-run"]) == 0
    assert "remove" in capsys.readouterr().out
    assert "stackemic-core" in machine.tools


def test_parser_exposes_uninstall_options() -> None:
    parser = build_parser()
    args = parser.parse_args(["uninstall", "--yes", "--only", "mcp", "--skip", "cli"])
    assert (args.only, args.skip) == (["mcp"], ["cli"])
    for flag in ("--plugins", "--source", "--vsix"):
        with pytest.raises(SystemExit):
            parser.parse_args(["uninstall", flag, "x"])
    subcommands = next(
        action
        for action in parser._actions
        if action.dest == "command"  # noqa: SLF001
    )
    assert "stackemic tool uninstall" in subcommands.choices["uninstall"].description


def test_uninstall_hands_off_from_the_tool_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap, "_runs_from_tool_environment", lambda probe: True)
    assert bootstrap.handoff_command(
        _UvxMachine(),
        command="uninstall",
        arguments=["--yes"],
        interactive=False,
        from_checkout=False,
    ) == [
        "uvx",
        "--quiet",
        "--isolated",
        "--from",
        f"stackemic-core[setup]=={TARGET}",
        "stackemic",
        "uninstall",
        "--yes",
    ]


def test_plain_interactive_uninstall_asks_components_only(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["setup", "--yes", "--only", "cli,mcp"]) == 0
    prompts: list[str] = []
    answers = iter(["mcp", "y"])

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr("stackemic.tooling.commands.setup.has_rich_ui", lambda: False)
    assert main(["uninstall"]) == 0
    assert not any("Plugins" in prompt for prompt in prompts)
    assert "[mcp,cli]" in prompts[0] or "[cli,mcp]" in prompts[0]
    assert "stackemic-mcp" not in machine.tools
    assert "stackemic-core" in machine.tools


def test_rich_interface_renders_uninstall_plan(tmp_path: Path) -> None:
    from rich.console import Console
    from stackemic.tooling.setup.ui_rich import RichUI

    machine = FakeMachine(tools={"stackemic-mcp": (TARGET, ())})
    plan = build_uninstall_plan(
        _environment(machine), {"mcp": Before()}, Selection(frozenset({"mcp"}))
    )
    console = Console(record=True, width=160)
    ui = RichUI(console)
    ui.header(Mode.UNINSTALL, "")
    ui.plan(plan)
    text = console.export_text()
    assert "Stackemic uninstall" in text
    assert "remove" in text


def test_state_accepts_only_install_commands_for_restore(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "state.json",
        json.dumps(
            {
                "schema": 2,
                "components": {"mcp": {"version": "0.1.0", "restore": ["rm", "-rf", "/"]}},
            }
        ),
    )
    with pytest.raises(ValueError, match="not an install command"):
        load_state(path)


def test_state_keeps_adapters_and_plugins_apart(tmp_path: Path) -> None:
    from stackemic.tooling.setup.state import SetupState, save_state

    path = tmp_path / "state.json"
    state = SetupState()
    state.record("cli", Before(version="0.1.0", adapters=("cli",), plugins=("auth",)))
    save_state(path, state)
    loaded = load_state(path).components["cli"]
    assert (loaded.adapters, loaded.plugins) == (("cli",), ("auth",))


def test_state_rejects_the_first_schema(tmp_path: Path) -> None:
    path = _write(tmp_path / "state.json", json.dumps({"schema": 1, "components": {}}))
    with pytest.raises(ValueError, match="unknown schema 1"):
        load_state(path)


# Coding agents through setmyvibe --------------------------------------------------------
# The fixture keeps every agent path under tmp_path/home and no real agent on PATH. An
# "installed" agent is a fake executable that setmyvibe finds and never runs: Codex and
# Cursor keep MCP servers in plain files.


def _json_run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, dict]:
    code = main(argv)
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def agent_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    home = tmp_path / "home"
    agent_bin = tmp_path / "agent-bin"
    agent_bin.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join([str(agent_bin), BIN, "/usr/bin", "/bin"]))
    # setmyvibe looks at the processes of the whole machine: no agent runs in the sandbox
    # unless a test says so.
    running: set[str] = set()
    monkeypatch.setattr(
        "setmyvibe.integrations.processes.Processes.running", lambda self, name: name in running
    )

    def install(name: str) -> None:
        executable = agent_bin / name
        executable.write_text("#!/bin/sh\nexit 1\n")
        executable.chmod(0o755)

    def configure(folder: str) -> None:
        (home / folder).mkdir(parents=True, exist_ok=True)

    def codex() -> dict | None:
        path = home / ".codex" / "config.toml"
        found = tomllib.loads(path.read_text()) if path.exists() else {}
        return found.get("mcp_servers", {}).get("stackemic-developer")

    def cursor() -> dict | None:
        path = home / ".cursor" / "mcp.json"
        found = json.loads(path.read_text()) if path.exists() else {}
        return found.get("mcpServers", {}).get("stackemic-developer")

    def claude() -> dict | None:
        path = home / ".claude.json"
        found = json.loads(path.read_text()) if path.exists() else {}
        return found.get("mcpServers", {}).get("stackemic-developer")

    return SimpleNamespace(
        home=home,
        install=install,
        configure=configure,
        codex=codex,
        cursor=cursor,
        claude=claude,
        running=running,
    )


def _agent_rows(payload: dict, key: str = "results") -> list[tuple[list[str], str]]:
    return [(row["hosts"], row["action"]) for row in payload["agents"][key]]


MCP_COMMAND = f"{BIN}/stackemic-mcp"


def test_setup_gives_the_mcp_server_to_the_installed_agents_by_default(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.install("codex")
    agent_home.configure(".codex")
    agent_home.configure(".cursor")  # configurable, but Cursor is not installed
    code, payload = _json_run(
        capsys, ["setup", "--yes", "--json", "--only", "cli,mcp", "--no-skills"]
    )
    assert code == 0, payload
    assert _agent_rows(payload) == [(["codex"], "create")]
    assert agent_home.codex() == {"command": MCP_COMMAND}
    assert agent_home.cursor() is None


def test_agents_flag_chooses_exactly_these_agents(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    agent_home.configure(".cursor")
    flags = ["setup", "--yes", "--json", "--only", "cli,mcp", "--no-skills"]
    code, payload = _json_run(capsys, [*flags, "--agents", "codex,cursor"])
    assert code == 0 and sorted(_agent_rows(payload)) == [
        (["codex"], "create"),
        (["cursor"], "create"),
    ]

    code, payload = _json_run(capsys, [*flags, "--agents", "cursor"])
    assert code == 0 and sorted(_agent_rows(payload)) == [
        (["codex"], "remove"),
        (["cursor"], "keep"),
    ]
    assert agent_home.codex() is None and agent_home.cursor() == {"command": MCP_COMMAND}

    code, payload = _json_run(capsys, [*flags, "--no-agents"])
    assert code == 0 and _agent_rows(payload) == [(["cursor"], "remove")]
    assert agent_home.cursor() is None


def test_agents_flags_are_validated_and_exclusive() -> None:
    parser = build_parser()
    assert parser.parse_args(["setup", "--agents", "claude,pi"]).agents == ["claude", "pi"]
    for argv in (
        ["setup", "--agents", "vim"],
        ["setup", "--agents", "codex", "--no-agents"],
        ["update", "--agents", "codex"],
        ["uninstall", "--no-agents"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_update_applies_the_entries_again_and_uninstall_removes_them(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    code, payload = _json_run(
        capsys,
        ["setup", "--yes", "--json", "--only", "cli,mcp", "--agents", "codex", "--no-skills"],
    )
    assert code == 0
    (agent_home.home / ".codex" / "config.toml").write_text("")  # the entry drifted away
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0, payload
    assert _agent_rows(payload) == [(["codex"], "create")]
    assert agent_home.codex() == {"command": MCP_COMMAND}

    code, payload = _json_run(capsys, ["uninstall", "--yes", "--json"])
    assert code == 0, payload
    assert _agent_rows(payload) == [(["codex"], "remove")]
    assert agent_home.codex() is None


def test_a_failed_mcp_install_configures_no_agent(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    machine.fail.add("stackemic-mcp")
    agent_home.configure(".codex")
    code, payload = _json_run(
        capsys, ["setup", "--yes", "--json", "--only", "cli,mcp", "--agents", "codex"]
    )
    assert code == 1
    assert "MCP server is not installed" in payload["agents"]["error"]
    assert agent_home.codex() is None


def test_a_foreign_agent_entry_is_a_conflict_and_stays(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    config = agent_home.home / ".codex" / "config.toml"
    original = '[mcp_servers.stackemic-developer]\ncommand = "/someone/else"\n'
    config.write_text(original)
    code, payload = _json_run(
        capsys,
        ["setup", "--yes", "--json", "--only", "cli,mcp", "--agents", "codex", "--no-skills"],
    )
    assert code == 1
    assert _agent_rows(payload, "plan") == [(["codex"], "conflict")]
    assert "Stackemic did not write" in payload["agents"]["error"]
    assert config.read_text() == original


def test_without_setmyvibe_setup_warns_and_installs_the_tools(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:  # noqa: ANN001
    from stackemic.tooling import agents

    monkeypatch.setattr(agents, "available", lambda: False)
    code, payload = _json_run(capsys, ["setup", "--yes", "--json", "--only", "cli,mcp"])
    assert code == 0
    assert payload["agents"] == {"plan": [], "results": [], "error": None, "next_steps": []}
    assert any("stackemic-core[setup]" in warning for warning in payload["warnings"])


def test_plain_wizard_agents_and_skills_steps_go_back_and_forth(
    machine: FakeMachine, agent_home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_home.configure(".codex")
    agent_home.configure(".cursor")
    answers = [
        "cli,mcp",  # 1 components
        "<",  # 2 agents: back
        "cli,mcp",  # 1 components
        "cursor",  # 2 agents
        "-",  # 3 skills: none
        "b",  # 4 plan: back to the skills
        "<",  # 3 skills: back to the agents
        "codex",  # 2 agents
        "stackemic-cli",  # 3 skills
        "y",  # 4 plan: install
    ]
    prompts = _answer_with(monkeypatch, answers)
    assert main(["setup"]) == 0
    output = sys.stdout.getvalue()
    assert output.count("Step 1 of 5: Components") == 2
    assert output.count("Step 2 of 5: Agents") == 3
    assert output.count("Step 3 of 5: Skills") == 3
    assert output.count("Step 4 of 5: Plan") == 2
    assert "Step 5 of 5: Install" in output
    assert [prompt.split(" ", 1)[0] for prompt in prompts].count("Skills,") == 3
    assert "codex     create   mcp:stackemic-developer" in output
    assert agent_home.codex() == {"command": MCP_COMMAND} and agent_home.cursor() is None
    skills = agent_home.home / ".agents" / "skills"
    assert sorted(path.name for path in skills.iterdir()) == ["stackemic-cli"]


def test_setup_without_the_mcp_server_still_installs_skills(
    machine: FakeMachine, agent_home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_home.configure(".codex")
    _answer_with(monkeypatch, ["cli", "codex", "", "y"])
    assert main(["setup"]) == 0
    output = sys.stdout.getvalue()
    assert "Step 3 of 5: Skills" in output and "skills" in output
    assert agent_home.codex() is None
    assert (agent_home.home / ".agents" / "skills" / "stackemic-cli" / "SKILL.md").is_file()


def _skills(home: Path) -> list[str]:
    folder = home / ".agents" / "skills"
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_setup_installs_every_skill_in_the_installed_agents_by_default(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    from stackemic.tooling import agents

    agent_home.install("codex")
    agent_home.configure(".codex")
    code, payload = _json_run(capsys, ["setup", "--yes", "--json", "--only", "cli,mcp"])
    assert code == 0, payload
    every = [skill.id for skill in agents.available_skills()]
    assert len(every) >= 10
    assert _skills(agent_home.home) == every
    rows = payload["agents"]["results"]
    assert sum(row["resource"].startswith("skill:") for row in rows) == len(every)
    copied = agent_home.home / ".agents" / "skills" / "stackemic-cli" / "SKILL.md"
    assert copied.read_bytes() == (agents.skill_root() / "stackemic-cli" / "SKILL.md").read_bytes()


def test_skills_flags_choose_exactly_these_skills(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    flags = ["setup", "--yes", "--json", "--only", "cli", "--agents", "codex"]
    assert _json_run(capsys, [*flags, "--skills", "stackemic-cli,stackemic-mcp"])[0] == 0
    assert _skills(agent_home.home) == ["stackemic-cli", "stackemic-mcp"]
    assert _json_run(capsys, [*flags, "--skills", "stackemic-mcp"])[0] == 0
    assert _skills(agent_home.home) == ["stackemic-mcp"]
    assert _json_run(capsys, [*flags, "--no-skills"])[0] == 0
    assert _skills(agent_home.home) == []


def test_skills_flags_are_validated_and_exclusive() -> None:
    parser = build_parser()
    parsed = parser.parse_args(["setup", "--skills", "stackemic-cli"])
    assert parsed.skills == ["stackemic-cli"]
    for argv in (
        ["setup", "--skills", "made-up"],
        ["setup", "--skills", "stackemic-cli", "--no-skills"],
        ["update", "--skills", "stackemic-cli"],
        ["uninstall", "--no-skills"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_update_copies_the_skills_again_and_uninstall_follows_the_cli(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    setup = ["setup", "--yes", "--json", "--only", "cli,mcp", "--agents", "codex"]
    assert _json_run(capsys, [*setup, "--skills", "stackemic-cli"])[0] == 0
    copied = agent_home.home / ".agents" / "skills" / "stackemic-cli" / "SKILL.md"
    copied.write_text("drifted")
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0, payload
    assert copied.read_text() != "drifted"

    code, payload = _json_run(capsys, ["uninstall", "--yes", "--json", "--only", "mcp"])
    assert code == 0, payload
    assert agent_home.codex() is None, "the MCP entry goes with the MCP server"
    assert _skills(agent_home.home) == ["stackemic-cli"], "the skills stay with the CLI"

    code, payload = _json_run(capsys, ["uninstall", "--yes", "--json"])
    assert code == 0, payload
    assert _skills(agent_home.home) == []


def _block_claude(agent_home: SimpleNamespace) -> None:
    """Claude Code runs and its command is not on PATH: setmyvibe must not edit
    ~/.claude.json, so the Claude MCP entry is blocked."""
    agent_home.configure(".claude")
    agent_home.configure(".codex")
    agent_home.running.add("claude")


def test_a_blocked_entry_fails_with_its_reason_and_update_retries_it(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys, tmp_path: Path
) -> None:  # noqa: ANN001
    _block_claude(agent_home)
    flags = ["--only", "cli,mcp", "--agents", "claude,codex", "--no-skills"]
    code, payload = _json_run(capsys, ["setup", "--yes", "--json", *flags])
    assert code == 1, payload
    error = payload["agents"]["error"]
    assert "Claude Code" in error and "mcp:stackemic-developer" in error
    assert "not on PATH" in error and "stackemic update" in error
    assert agent_home.codex() == {"command": MCP_COMMAND}, "the other agents are written"
    assert agent_home.claude() is None
    assert payload["agents"]["next_steps"] == ["Restart Codex."], "nothing was written for Claude"
    saved = json.loads(_state_file(tmp_path).read_text())["agents"]
    assert saved == {"agents": ["claude", "codex"], "server": True, "skills": []}

    agent_home.running.clear()  # Claude Code is closed
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0, payload
    assert agent_home.claude() is not None, "update writes the entry that setup could not"
    assert (["claude"], "create") in _agent_rows(payload)


def test_a_blocked_entry_shows_a_failed_line_and_an_agents_summary_line(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    _block_claude(agent_home)
    code = main(["setup", "--yes", "--only", "cli,mcp", "--agents", "claude,codex", "--no-skills"])
    output = capsys.readouterr().out
    assert code == 1
    failed = [line for line in output.splitlines() if line.strip().startswith("failed:")]
    assert len(failed) == 1 and "Claude Code" in failed[0], output
    summary = output[output.index("Summary:") :]
    assert "  agents    failed  1 written, 1 not written" in summary, summary
    assert "Next: Restart Codex." in output and "Restart Claude Code" not in output


def test_a_failed_agent_apply_writes_nothing_and_shows_no_next_steps(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".claude")
    agent_home.configure(".codex")
    agent_home.install("claude")  # the claude command fails every change
    code = main(["setup", "--yes", "--only", "cli,mcp", "--agents", "claude,codex", "--no-skills"])
    output = capsys.readouterr().out
    assert code == 1
    assert agent_home.codex() is None and agent_home.claude() is None, "setmyvibe rolled back"
    failed = [line for line in output.splitlines() if line.strip().startswith("failed:")]
    assert len(failed) == 1, output
    assert "Next:" not in output, output
    summary = output[output.index("Summary:") :]
    assert "  agents    failed  2 not written" in summary, summary


def test_the_agents_summary_line_counts_the_writes(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    argv = ["setup", "--yes", "--only", "cli,mcp", "--agents", "codex", "--no-skills"]
    assert main(argv) == 0
    assert "  agents    done  1 written" in capsys.readouterr().out
    assert main(argv) == 0
    assert "  agents    kept  1 kept" in capsys.readouterr().out


def test_update_follows_the_saved_choice_and_gets_new_skills(
    machine: FakeMachine,
    agent_home: SimpleNamespace,
    capsys,  # noqa: ANN001
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from stackemic.tooling import agents

    packaged = tmp_path / "packaged-skills"
    packaged.mkdir()
    shutil.copytree(agents.skill_root() / "stackemic-cli", packaged / "stackemic-cli")
    monkeypatch.setattr(agents, "skill_root", lambda: packaged)
    agent_home.configure(".codex")
    setup = ["setup", "--yes", "--json", "--only", "cli", "--agents", "codex"]
    assert _json_run(capsys, setup)[0] == 0
    assert _skills(agent_home.home) == ["stackemic-cli"]
    saved = json.loads(_state_file(tmp_path).read_text())["agents"]
    assert saved == {"agents": ["codex"], "server": False, "skills": None}, "every skill"

    # The next release has one more skill: update installs it, as setup chose every skill.
    shutil.copytree(
        Path(agents.__file__).parent / "skills" / "stackemic-mcp", packaged / "stackemic-mcp"
    )
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0, payload
    assert _skills(agent_home.home) == ["stackemic-cli", "stackemic-mcp"]


def test_uninstall_clears_the_saved_choice(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys, tmp_path: Path
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    setup = ["setup", "--yes", "--json", "--only", "cli,mcp", "--agents", "codex"]
    assert _json_run(capsys, [*setup, "--skills", "stackemic-cli"])[0] == 0
    assert _json_run(capsys, ["uninstall", "--yes", "--json", "--only", "mcp"])[0] == 0
    saved = json.loads(_state_file(tmp_path).read_text())["agents"]
    assert saved == {"agents": ["codex"], "server": False, "skills": ["stackemic-cli"]}
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0 and agent_home.codex() is None, "update does not bring the server back"
    assert _json_run(capsys, ["uninstall", "--yes", "--json"])[0] == 0
    assert not _state_file(tmp_path).exists()


def test_update_without_a_saved_choice_leaves_the_agents_alone(
    machine: FakeMachine, agent_home: SimpleNamespace, capsys, tmp_path: Path
) -> None:  # noqa: ANN001
    agent_home.configure(".codex")
    setup = ["setup", "--yes", "--json", "--only", "cli,mcp", "--agents", "codex"]
    assert _json_run(capsys, [*setup, "--skills", "stackemic-cli"])[0] == 0
    state = _state_file(tmp_path)
    data = json.loads(state.read_text())
    data["agents"] = None  # a lost choice must not remove the entries
    state.write_text(json.dumps(data))
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0, payload
    assert payload["agents"]["plan"] == []
    assert agent_home.codex() == {"command": MCP_COMMAND}
    assert _skills(agent_home.home) == ["stackemic-cli"]


# The MCP servers of the installed apps ------------------------------------------------


@pytest.fixture
def mcp_apps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agent_home: SimpleNamespace
) -> SimpleNamespace:
    """Two installed apps with one closed server each, and Codex installed."""
    from stackemic.runtime.application_service import environment_file
    from stackemic.tooling import app_mcp
    from stackemic.tooling.toolbox import management, mcp_credentials

    from tools.test_runtime_isolation import use_account_runtime_root

    agent_home.install("codex")
    agent_home.configure(".codex")
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")
    monkeypatch.setattr(environment_file, "environment_root", lambda: tmp_path / "environments")
    names = ["shop", "blog"]
    monkeypatch.setattr(management, "installed_applications", lambda interface=None: tuple(names))
    failures: dict[str, str] = {}
    ready: set[str] = set()
    expires: dict[str, str] = {}
    calls: list[tuple[str, str]] = []

    def run_app(target, operation: str, args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append((target.app, operation))
        if operation == "credential" and target.app in failures:
            return subprocess.CompletedProcess([], 1, "", failures[target.app])
        state = {
            "app": target.app,
            "development": False,
            "environment_file": None,
            "login_service": False,
            "running": False,
            "servers": [
                {
                    "server": "support",
                    "auth": "application-context",
                    "command": f"/tools/bin/{target.app}-mcp",
                    "args": [],
                    "env": {},
                    "http_path": "/mcp/support",
                    "credential_file": "/private/support.json",
                    "credential_ready": target.app in ready,
                    "credential_expires": expires.get(target.app),
                    "credential_days": 365,
                }
            ],
        }
        return subprocess.CompletedProcess(
            [], 0, json.dumps(state if operation == "entries" else {}), ""
        )

    monkeypatch.setattr(app_mcp, "run_app", run_app)

    def entries() -> list[str]:
        path = agent_home.home / ".codex" / "config.toml"
        found = tomllib.loads(path.read_text()) if path.exists() else {}
        return sorted(set(found.get("mcp_servers", {})) - {"stackemic-developer"})

    return SimpleNamespace(
        names=names,
        failures=failures,
        ready=ready,
        expires=expires,
        calls=calls,
        entries=entries,
    )


APP_FLAGS = ["--yes", "--json", "--only", "cli,mcp", "--no-skills"]


def test_setup_asks_for_the_apps_after_the_skills() -> None:
    from stackemic.tooling.agents import Agent
    from stackemic.tooling.commands.setup import _wizard_stages

    found = (Agent("codex", "Codex", True, True, None, (), None),)

    assert _wizard_stages(Mode.SETUP, found, ("codex",), ("shop",)) == [
        "components",
        "agents",
        "skills",
        "apps",
        "plan",
        "run",
    ]


def test_setup_without_an_mcp_app_has_no_apps_step() -> None:
    from stackemic.tooling.agents import Agent
    from stackemic.tooling.commands.setup import _wizard_stages

    found = (Agent("codex", "Codex", True, True, None, (), None),)

    assert "apps" not in _wizard_stages(Mode.SETUP, found, ("codex",), ())


def test_setup_yes_changes_only_apps_that_are_set_up(
    machine: FakeMachine, mcp_apps: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    code, payload = _json_run(capsys, ["setup", *APP_FLAGS])
    assert code == 0, payload
    assert payload["apps"] == [] and mcp_apps.entries() == []

    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0
    code, payload = _json_run(capsys, ["setup", *APP_FLAGS])

    assert code == 0 and [item["app"] for item in payload["apps"]] == ["shop"]
    assert mcp_apps.entries() == ["shop-support"]


def test_apps_flag_chooses_exactly_these_apps(
    machine: FakeMachine, mcp_apps: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop,blog"])[0] == 0
    assert mcp_apps.entries() == ["blog-support", "shop-support"]

    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "blog"])[0] == 0

    assert mcp_apps.entries() == ["blog-support"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(["setup", "--apps", "unknown"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["update", "--apps", "shop"])


def test_no_apps_removes_the_app_entries(
    machine: FakeMachine, mcp_apps: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0

    assert _json_run(capsys, ["setup", *APP_FLAGS, "--no-apps"])[0] == 0

    assert mcp_apps.entries() == []


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize(
    "command",
    [["setup", *APP_FLAGS, "--no-apps"], ["uninstall", "--yes", "--json"]],
    ids=["setup", "uninstall"],
)
def test_json_reports_each_removed_app(
    machine: FakeMachine,
    mcp_apps: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    command: list[str],
    failed: bool,
) -> None:  # noqa: ANN001
    from stackemic.tooling import agents, app_mcp

    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0
    if failed:
        refused = agents.AgentResult((), (), error="boom")
        monkeypatch.setattr(app_mcp, "apply_removal", lambda target: refused)

    code, payload = _json_run(capsys, command)

    assert code == int(failed), payload
    removed = [item for item in payload["apps"] if item["app"] == "shop"]
    assert [item["agents"]["error"] for item in removed] == ["boom" if failed else None]
    assert [row["action"] for row in removed[0]["agents"]["plan"]] == ["remove"]


def test_one_failed_app_does_not_stop_the_others(
    machine: FakeMachine, mcp_apps: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    mcp_apps.failures["shop"] = "Toolbox error: Several users are active. Use --user ACCOUNT.\n"

    code, payload = _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop,blog"])

    assert code == 1
    errors = {item["app"]: item["agents"]["error"] for item in payload["apps"]}
    assert "stackemic mcp setup shop --user ACCOUNT" in errors["shop"]
    assert errors["blog"] is None and mcp_apps.entries() == ["blog-support"]


def test_update_writes_the_app_entries_again(
    machine: FakeMachine, mcp_apps: SimpleNamespace, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0
    (agent_home.home / ".codex" / "config.toml").write_text("")

    code, payload = _json_run(capsys, ["update", "--yes", "--json"])

    assert code == 0, payload
    assert [item["app"] for item in payload["apps"]] == ["shop"]
    assert mcp_apps.entries() == ["shop-support"]


def _keeps_the_http_entry(
    mcp_apps: SimpleNamespace, agent_home: SimpleNamespace, capsys, command: list[str]
) -> None:  # noqa: ANN001
    url = ["mcp", "setup", "shop", "--url", "https://shop.example.com", "--agents", "codex"]
    assert _json_run(capsys, [*url, "--yes", "--json"])[0] == 0
    config = agent_home.home / ".codex" / "config.toml"

    def entry() -> dict:
        return tomllib.loads(config.read_text())["mcp_servers"]["shop-support"]

    before = entry()
    mcp_apps.calls.clear()

    code, payload = _json_run(capsys, command)

    assert code == 0, payload
    assert entry() == before
    assert ("shop", "credential") not in mcp_apps.calls


def test_update_keeps_the_http_entries_of_an_app(
    machine: FakeMachine, mcp_apps: SimpleNamespace, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    _keeps_the_http_entry(mcp_apps, agent_home, capsys, ["update", "--yes", "--json"])


def test_setup_yes_keeps_the_http_entries_of_an_app(
    machine: FakeMachine, mcp_apps: SimpleNamespace, agent_home: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    _keeps_the_http_entry(mcp_apps, agent_home, capsys, ["setup", *APP_FLAGS])


def test_update_warns_before_a_credential_expires(
    machine: FakeMachine, mcp_apps: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0
    mcp_apps.ready.add("shop")
    mcp_apps.expires["shop"] = (datetime.now(UTC) + timedelta(days=5)).isoformat()

    code, payload = _json_run(capsys, ["update", "--yes", "--json"])

    assert code == 0
    assert any(
        text.startswith("shop: The credential of shop-support expires on")
        for text in payload["warnings"]
    )


def test_update_reports_an_expired_credential(
    machine: FakeMachine, mcp_apps: SimpleNamespace, capsys
) -> None:  # noqa: ANN001
    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0
    mcp_apps.expires["shop"] = "2020-12-27T00:00:00+00:00"
    mcp_apps.calls.clear()

    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 0 and ("shop", "credential") in mcp_apps.calls

    mcp_apps.failures["shop"] = "Toolbox error: Several users are active. Use --user ACCOUNT.\n"
    code, payload = _json_run(capsys, ["update", "--yes", "--json"])
    assert code == 1
    assert "stackemic mcp setup shop --user ACCOUNT" in payload["apps"][0]["agents"]["error"]


def test_uninstall_of_the_cli_removes_the_app_entries_and_credentials(
    machine: FakeMachine, mcp_apps: SimpleNamespace, tmp_path: Path, capsys
) -> None:  # noqa: ANN001
    from stackemic.tooling.toolbox import mcp_credentials

    assert _json_run(capsys, ["setup", *APP_FLAGS, "--apps", "shop"])[0] == 0
    credential = mcp_credentials.credential_file("stackemic-app-shop", "shop", "support")
    mcp_credentials.write_credential(credential, {"authorization": "Bearer x"})

    code, payload = _json_run(capsys, ["uninstall", "--yes", "--json"])

    assert code == 0, payload
    assert mcp_apps.entries() == [] and not credential.exists()
