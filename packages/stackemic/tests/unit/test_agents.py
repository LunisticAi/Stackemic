"""Agent configuration through setmyvibe, against a sandbox home folder."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from stackemic.tooling import agents
from stackemic.tooling.agents import Server

from packages.stackemic.tests.agent_sandbox import PROBE, exists_outside_application_folders
from tools import sync_packaged_skills

SERVER = Server("stackemic", "/opt/uv/bin/stackemic-mcp")


@pytest.fixture(autouse=True)
def sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every agent path and the setmyvibe state live under tmp_path; no agent is on PATH."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name, folder in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_STATE_HOME", ".local/state"),
        ("XDG_CACHE_HOME", ".cache"),
    ):
        monkeypatch.setenv(name, str(home / folder))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    # setmyvibe looks at the processes of the whole machine: none runs in the sandbox.
    _running(monkeypatch, ())
    monkeypatch.setattr(PROBE, exists_outside_application_folders)
    return home


def _running(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]) -> None:
    """Only ``names`` run: setmyvibe asks the processes of the whole machine otherwise."""
    monkeypatch.setattr(
        "setmyvibe.integrations.processes.Processes.running", lambda self, name: name in names
    )


def _codex_config(home: Path) -> dict:
    path = home / ".codex" / "config.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_host_ids_match_setmyvibe() -> None:
    import setmyvibe

    with setmyvibe.session() as owner:
        detections = owner.configuration.hosts()["detections"]
    assert agents.HOST_IDS == tuple(item["host_id"] for item in detections)


def test_the_core_runtime_never_imports_setmyvibe() -> None:
    code = (
        "import sys, stackemic, stackemic.runtime, stackemic.tooling.agents; "
        "print('setmyvibe' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert result.stdout.strip() == "False"


def test_missing_setmyvibe_names_the_install_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "setmyvibe", None)
    assert agents.available() is False
    with pytest.raises(agents.AgentsUnavailable, match=r"stackemic-core\[setup\]"):
        agents.detect_agents()


def test_detect_lists_every_agent_with_its_reason(sandbox_home: Path) -> None:
    (sandbox_home / ".codex").mkdir()
    found = {agent.id: agent for agent in agents.detect_agents()}
    assert tuple(found) == agents.HOST_IDS
    assert found["codex"].configurable and not found["codex"].installed
    assert not found["cursor"].configurable
    assert found["cursor"].reasons


def test_plan_apply_keep_and_remove_one_owner(sandbox_home: Path) -> None:
    (sandbox_home / ".codex").mkdir()
    plan = agents.plan_servers(agents.OWNER, [SERVER], ["codex"])
    assert [(c.hosts, c.resource, c.action) for c in plan.changes] == [
        (("codex",), "mcp:stackemic", "create")
    ]
    assert not (sandbox_home / ".codex" / "config.toml").exists(), "a plan writes nothing"
    result = agents.apply(plan)
    assert result.ok, result.error
    assert _codex_config(sandbox_home)["mcp_servers"]["stackemic"]["command"] == SERVER.command
    assert agents.owned_hosts(agents.OWNER) == ("codex",)

    again = agents.plan_servers(agents.OWNER, [SERVER], ["codex"])
    assert [c.action for c in again.changes] == ["keep"] and not again.writes

    removal = agents.plan_removal(agents.OWNER)
    assert [c.action for c in removal.changes] == ["remove"]
    assert agents.apply(removal).ok
    assert "stackemic" not in _codex_config(sandbox_home).get("mcp_servers", {})
    assert agents.owned_hosts(agents.OWNER) == ()


def test_an_entry_that_codex_mcp_add_wrote_is_taken_over(sandbox_home: Path) -> None:
    config = sandbox_home / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text(
        '[mcp_servers.stackemic]\ncommand = "/opt/uv/bin/stackemic-mcp"\nargs = ["--old"]\n'
    )
    plan = agents.plan_servers(agents.OWNER, [SERVER], ["codex"])
    assert not plan.problems, plan.changes
    assert agents.apply(plan).ok
    assert _codex_config(sandbox_home)["mcp_servers"]["stackemic"].get("args", []) == []


def test_an_adopted_entry_is_owned_and_removed_later(sandbox_home: Path) -> None:
    config = sandbox_home / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('[mcp_servers.stackemic]\ncommand = "/opt/uv/bin/stackemic-mcp"\n')

    plan = agents.plan_servers(agents.OWNER, [SERVER], ["codex"])
    assert [c.action for c in plan.changes] == ["adopt"]
    assert agents.apply(plan).ok
    assert agents.owned_resources(agents.OWNER) == {"mcp:stackemic": ("codex",)}

    assert agents.apply(agents.plan_removal(agents.OWNER)).ok
    assert "stackemic" not in _codex_config(sandbox_home).get("mcp_servers", {})


HTTP_SERVER = Server(
    "shop-support",
    url="https://shop.example/mcp/support",
    headers={"Authorization": {"env": "SHOP_SUPPORT_AUTHORIZATION"}},
)


def test_http_entry_references_the_token_variable() -> None:
    codex = agents.entry("codex", HTTP_SERVER)
    cursor = agents.entry("cursor", HTTP_SERVER)

    assert codex["env_http_headers"] == {"Authorization": "SHOP_SUPPORT_AUTHORIZATION"}
    assert cursor["headers"] == {"Authorization": "${env:SHOP_SUPPORT_AUTHORIZATION}"}


def test_an_agent_without_variable_syntax_never_gets_the_value(
    sandbox_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHOP_SUPPORT_AUTHORIZATION", "FAKE-TOKEN")
    for folder in (".codex", ".config/Code/User"):
        (sandbox_home / folder).mkdir(parents=True)

    plan = agents.plan_servers(agents.OWNER, [HTTP_SERVER], ["codex", "copilot"])
    actions = {c.hosts: c.action for c in plan.changes}
    assert actions == {("codex",): "create", ("copilot",): "blocked"}, plan.changes
    result = agents.apply(plan)
    with pytest.raises(agents.AgentConfigError) as refused:
        agents.entries_text("copilot", [HTTP_SERVER])

    blocked = next(c for c in result.changes if c.action == "blocked")
    assert blocked.reason == "it would store the token as text in its configuration"
    assert "FAKE-TOKEN" not in f"{plan}{result}{refused.value}"
    for path in sandbox_home.rglob("*"):
        if path.is_file():
            assert "FAKE-TOKEN" not in path.read_text(encoding="utf-8", errors="replace"), path
    assert os.environ["SHOP_SUPPORT_AUTHORIZATION"] == "FAKE-TOKEN"


def test_a_foreign_entry_is_a_conflict_and_nothing_is_written(sandbox_home: Path) -> None:
    config = sandbox_home / ".codex" / "config.toml"
    config.parent.mkdir()
    original = '[mcp_servers.stackemic]\ncommand = "/somewhere/else"\n'
    config.write_text(original)
    plan = agents.plan_servers(agents.OWNER, [SERVER], ["codex"])
    assert [c.action for c in plan.problems] == ["conflict"]
    result = agents.apply(plan)
    assert not result.ok and "Stackemic did not write" in (result.error or "")
    assert config.read_text() == original
    assert result.next_steps == ()


def test_a_conflict_stops_every_write_of_the_plan(sandbox_home: Path) -> None:
    config = sandbox_home / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('[mcp_servers.stackemic]\ncommand = "/somewhere/else"\n')
    (sandbox_home / ".cursor").mkdir()
    plan = agents.plan_servers(agents.OWNER, [SERVER], ["codex", "cursor"])
    result = agents.apply(plan)
    assert not result.ok
    assert sorted((c.hosts, c.action) for c in result.changes) == [
        (("codex",), "conflict"),
        (("cursor",), "failed"),
    ]
    assert not (sandbox_home / ".cursor" / "mcp.json").exists()
    assert result.next_steps == ()


def _failing_claude(bin_dir: Path) -> None:
    """A claude command that reports its version and fails every change."""
    claude = bin_dir / "claude"
    claude.write_text(
        '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "2.1.346 (Claude Code)"; exit 0; fi\n'
        'echo "claude: cannot write" >&2\nexit 1\n'
    )
    claude.chmod(0o755)


def test_a_failed_apply_is_rolled_back_and_reports_nothing_written(
    sandbox_home: Path, tmp_path: Path
) -> None:
    for folder in (".claude", ".codex"):
        (sandbox_home / folder).mkdir()
    _failing_claude(tmp_path / "bin")
    plan = agents.plan_resources(agents.OWNER, SERVER, ["claude", "codex"], {})
    assert plan.writes and not plan.problems, plan.changes
    result = agents.apply(plan)
    assert not result.ok and result.error
    assert {c.action for c in result.changes} == {"failed"}, result.changes
    assert result.next_steps == (), "nothing was written, so no agent needs a restart"
    assert "stackemic" not in _codex_config(sandbox_home).get("mcp_servers", {})


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("claude", {"type": "stdio", "command": SERVER.command, "args": []}),
        ("codex", {"command": SERVER.command}),
        ("opencode", {"type": "local", "command": [SERVER.command]}),
        ("copilot", {"type": "stdio", "command": SERVER.command}),
    ],
)
def test_entry_uses_the_shape_of_each_host(host: str, expected: dict) -> None:
    entry = agents.entry(host, SERVER)
    for key, value in expected.items():
        assert entry.get(key, [] if key == "args" else None) == value, entry


def test_entry_writes_nothing(sandbox_home: Path) -> None:
    for host in agents.HOST_IDS:
        agents.entry(host, Server("shop-support", "/x/shop", ("--app", "shop"), {"A": "1"}))
    assert not any(path.is_file() for path in sandbox_home.rglob("*"))


def test_owner_of_an_application() -> None:
    assert agents.owner_for("Shop_App", development=False) == "stackemic-app-shop-app"
    assert agents.owner_for("Shop_App", development=True) == "stackemic-checkout-shop-app"


def test_developer_server_path() -> None:
    assert agents.developer_server(Path("/b")).command == "/b/stackemic-mcp"
    assert agents.developer_server(Path("/b"), windows=True).command.endswith("stackemic-mcp.exe")


def test_plan_resources_keeps_exactly_the_chosen_agents(sandbox_home: Path) -> None:
    for folder in (".codex", ".cursor"):
        (sandbox_home / folder).mkdir()
    both = agents.plan_resources(agents.OWNER, SERVER, ["codex", "cursor"], {})
    assert agents.apply(both).ok
    assert agents.owned_hosts(agents.OWNER) == ("codex", "cursor")

    plan = agents.plan_resources(agents.OWNER, SERVER, ["cursor"], {})
    assert sorted((c.hosts, c.action) for c in plan.changes) == [
        (("codex",), "remove"),
        (("cursor",), "keep"),
    ]
    assert agents.apply(plan).ok
    assert agents.owned_hosts(agents.OWNER) == ("cursor",)

    cleared = agents.plan_resources(agents.OWNER, None, [], {})
    assert [(c.hosts, c.action) for c in cleared.changes] == [(("cursor",), "remove")]
    assert agents.apply(cleared).ok
    assert agents.plan_resources(agents.OWNER, None, [], {}).changes == ()


def test_packaged_skills_match_the_dispatched_skills() -> None:
    """Setup installs skills from the package. Run tools/sync_packaged_skills.py after a
    docsdoc dispatch when this fails."""
    root = Path(__file__).resolve().parents[4]
    dispatched = root / ".agents" / "skills"
    packaged = agents.skill_root()
    names = sorted(path.name for path in dispatched.iterdir() if (path / "SKILL.md").is_file())
    assert [skill.id for skill in agents.available_skills()] == names
    for name in names:
        expected = sync_packaged_skills.packaged_text(
            (dispatched / name / "SKILL.md").read_text(encoding="utf-8")
        )
        assert (packaged / name / "SKILL.md").read_text(encoding="utf-8") == expected, name


def test_packaged_skill_links_resolve_from_the_package() -> None:
    """A packaged skill ships without the repository docs: each relative link must stay
    inside the packaged skills, and each repository link must point to the release tag."""
    packaged = agents.skill_root()
    tag_prefix = f"{sync_packaged_skills.REPOSITORY_URL}/blob/v{sync_packaged_skills.version()}/"
    for skill_file in sorted(packaged.glob("*/SKILL.md")):
        for target in sync_packaged_skills.LINK.findall(skill_file.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://")):
                if target.startswith(sync_packaged_skills.REPOSITORY_URL):
                    assert target.startswith(tag_prefix), (skill_file.parent.name, target)
                continue
            path = target.split("#", 1)[0]
            if not path:
                continue
            resolved = (skill_file.parent / path).resolve()
            assert resolved.is_relative_to(packaged.resolve()), (skill_file.parent.name, target)
            assert resolved.exists(), (skill_file.parent.name, target)


def test_packaged_text_rewrites_only_repository_links() -> None:
    text = (
        "[a](../../../docs/user/01-start/01-install.md#uv) [b](../stackemic-cli/SKILL.md) "
        "[c](#local) [d](https://example.com/x)"
    )
    tag = f"{sync_packaged_skills.REPOSITORY_URL}/blob/v{sync_packaged_skills.version()}"
    assert sync_packaged_skills.packaged_text(text) == (
        f"[a]({tag}/docs/user/01-start/01-install.md#uv) [b](../stackemic-cli/SKILL.md) "
        "[c](#local) [d](https://example.com/x)"
    )


def test_a_version_change_updates_every_repository_link(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_packaged_skills, "version", lambda: "9.9.9")
    prefix = re.escape(f"{sync_packaged_skills.REPOSITORY_URL}/blob/v")
    versions: set[str] = set()
    for skill_file in sorted(sync_packaged_skills.SOURCE.glob("*/SKILL.md")):
        packaged = sync_packaged_skills.packaged_text(skill_file.read_text(encoding="utf-8"))
        versions.update(re.findall(rf"{prefix}([^/]+)/", packaged))

    assert versions == {"9.9.9"}


def test_available_skills_read_their_description() -> None:
    found = {skill.id: skill for skill in agents.available_skills()}
    assert found["stackemic-cli"].description.startswith("Publish and customize")


def test_skills_are_copied_to_each_agent_and_removed(sandbox_home: Path) -> None:
    for folder in (".claude", ".codex"):
        (sandbox_home / folder).mkdir()
    skills = {"stackemic-cli": ("claude", "codex"), "stackemic-mcp": ("claude",)}
    plan = agents.plan_resources(agents.OWNER, None, [], skills)
    assert sorted((c.hosts, c.resource, c.action) for c in plan.changes) == [
        (("claude",), "skill:stackemic-cli", "create"),
        (("claude",), "skill:stackemic-mcp", "create"),
        (("codex",), "skill:stackemic-cli", "create"),
    ]
    assert agents.apply(plan).ok
    copied = sandbox_home / ".claude" / "skills" / "stackemic-cli" / "SKILL.md"
    assert copied.is_file() and not copied.is_symlink()
    assert (sandbox_home / ".agents" / "skills" / "stackemic-cli" / "SKILL.md").is_file()
    assert agents.owned_resources(agents.OWNER) == {
        "skill:stackemic-cli": ("claude", "codex"),
        "skill:stackemic-mcp": ("claude",),
    }
    assert agents.apply(agents.plan_resources(agents.OWNER, None, [], {})).ok
    assert not (sandbox_home / ".claude" / "skills" / "stackemic-cli").exists()


def test_a_stackemic_skill_installed_earlier_is_taken_over(sandbox_home: Path) -> None:
    (sandbox_home / ".claude").mkdir()
    earlier = sandbox_home / ".claude" / "skills" / "stackemic-cli"
    earlier.mkdir(parents=True)
    (earlier / "SKILL.md").write_text("---\nname: stackemic-cli\ndescription: old\n---\nold\n")
    plan = agents.plan_resources(agents.OWNER, None, [], {"stackemic-cli": ("claude",)})
    assert not plan.problems, plan.changes
    assert agents.apply(plan).ok
    assert "old" not in (earlier / "SKILL.md").read_text()


def test_a_foreign_skill_folder_is_a_conflict(sandbox_home: Path) -> None:
    (sandbox_home / ".claude").mkdir()
    foreign = sandbox_home / ".claude" / "skills" / "stackemic-cli"
    foreign.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("---\nname: something-else\n---\nmine\n")
    plan = agents.plan_resources(agents.OWNER, None, [], {"stackemic-cli": ("claude",)})
    assert [c.action for c in plan.problems] == ["conflict"]
    assert not agents.apply(plan).ok
    assert "mine" in (foreign / "SKILL.md").read_text()


def test_a_blocked_entry_is_skipped_and_named_with_its_fix(
    sandbox_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for folder in (".claude", ".codex"):
        (sandbox_home / folder).mkdir()
    _running(monkeypatch, ("claude",))
    plan = agents.plan_resources(agents.OWNER, SERVER, ["claude", "codex"], {})
    result = agents.apply(plan, retry="stackemic update")
    assert result.error == (
        "Not written: Claude Code mcp:stackemic ("
        f"{next(c.reason for c in result.changes if c.action == 'blocked')})"
        ". Fix this, then run stackemic update."
    )
    assert "not on PATH" in result.error
    assert _codex_config(sandbox_home)["mcp_servers"]["stackemic"]["command"] == SERVER.command
    assert result.next_steps == ("Restart Codex.",)


def test_a_plan_with_only_blocked_entries_is_an_error(
    sandbox_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (sandbox_home / ".claude").mkdir()
    _running(monkeypatch, ("claude",))
    plan = agents.plan_resources(agents.OWNER, SERVER, ["claude"], {})
    assert not plan.writes
    result = agents.apply(plan)
    assert result.error and result.error.endswith("then run the command again.")
    assert result.next_steps == ()


@pytest.mark.parametrize("host", agents.HOST_IDS)
def test_an_http_entry_is_found_for_each_agent(sandbox_home: Path, host: str) -> None:
    server = agents.Server("shop-catalog", url="https://shop.example.com/mcp", hosts=(host,))
    local = agents.Server("shop-catalog", "/tools/bin/shop-mcp", hosts=(host,))
    assert agents.apply(agents.plan_servers("stackemic-app-shop", [server], (host,))).ok
    assert agents.has_http_entries("stackemic-app-shop")

    assert agents.apply(agents.plan_servers("stackemic-app-shop", [local], (host,))).ok

    assert not agents.has_http_entries("stackemic-app-shop")
