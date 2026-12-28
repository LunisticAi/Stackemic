from __future__ import annotations

import json
import re
from pathlib import Path

from stackemic.tooling.agent_hook import MUTATION_TOOL_NAMES

ROOT = Path(__file__).resolve().parents[4]
PLUGIN_ROOT = ROOT / "packages" / "apps" / "stackemic-codex"


def test_stackemic_codex_plugin_manifest_points_at_skill_directory() -> None:
    manifest = json.loads(
        (PLUGIN_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
    )

    assert manifest["name"] == "stackemic-codex"
    assert manifest["version"].startswith("0.1.0+codex.")
    assert manifest["skills"] == "./skills/"
    assert "mcpServers" not in manifest
    assert "hooks" not in manifest
    assert manifest["interface"]["capabilities"] == ["Hooks", "Code Intelligence"]


def test_stackemic_codex_plugin_uses_default_hook_file() -> None:
    hook_config = json.loads((PLUGIN_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))

    post_tool_hooks = hook_config["hooks"]["PostToolUse"]
    command_hook = post_tool_hooks[0]["hooks"][0]
    matcher = post_tool_hooks[0]["matcher"]
    expected_tools = MUTATION_TOOL_NAMES | {"Write", "Edit", "MultiEdit", "Patch"}
    registered_tools = set(matcher.removeprefix("^(").removesuffix(")$").split("|"))
    assert registered_tools == expected_tools
    assert all(re.fullmatch(matcher, tool_name) for tool_name in expected_tools)
    assert re.fullmatch(matcher, "read") is None
    assert command_hook["type"] == "command"
    assert command_hook["command"] == (
        "uv run --no-sync python -I -m stackemic.tooling.agent_hook codex-post-tool-use"
    )
    assert command_hook["statusMessage"] == "checking Stackemic diagnostics"
