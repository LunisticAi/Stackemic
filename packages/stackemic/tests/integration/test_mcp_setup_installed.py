"""An installed app and its MCP client, through ``mcp setup`` and through ``stackemic setup``.

The app is a uv tool that is built from wheels of this checkout. A FastMCP client starts exactly
the entry that Codex would start. Only the home folder and the uv tool folders are replaced.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ._mcp_shop import EMAIL, ROOT, installed_shop

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required"),
]

ENTRY = "shop-support"


@pytest.fixture(scope="module")
def wheels(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("shop-wheels")
    for package in (
        "packages/stackemic",
        "packages/adapters/starlette",
        "packages/adapters/cli",
        "packages/adapters/fastmcp",
        "packages/adapters/fastmcp/relay",
        "packages/plugins/auth",
    ):
        result = subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", str(folder), str(ROOT / package)],
            capture_output=True,
            text=True,
            # The native relay compiles with cargo on a cold target directory.
            timeout=600,
        )
        assert result.returncode == 0, result.stderr[-1200:]
    return folder


def test_an_installed_app_serves_the_agent_that_setup_registers(
    tmp_path: Path, wheels: Path
) -> None:
    with installed_shop(tmp_path, wheels) as shop:
        shop.stackemic("mcp", "setup", "shop", "--agents", "codex", "--yes")

        entry = shop.entry(ENTRY)
        assert entry is not None
        assert Path(entry["command"]) == shop.bin / "shop-mcp"
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL

        shop.stackemic("tool", "upgrade", "shop")
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL

        shop.stackemic("mcp", "remove", "shop", "--yes")
        assert shop.entry(ENTRY) is None
        assert not list(shop.credentials.rglob("*.json"))


def _app(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    payload = json.loads(result.stdout)
    (found,) = payload["apps"]
    assert found["app"] == "shop"
    assert not found["agents"]["error"]
    return found


def _actions(found: dict[str, Any], part: str) -> set[str]:
    return {row["action"] for row in found["agents"][part]}


def test_setup_update_and_uninstall_carry_the_servers_of_an_installed_app(
    tmp_path: Path, wheels: Path
) -> None:
    with installed_shop(tmp_path, wheels) as shop:
        source = ("--source", str(ROOT), "--only", "cli", "--yes", "--json")
        agents = ("--agents", "codex", "--no-skills")

        found = _app(shop.stackemic("setup", *source, *agents, "--apps", "shop"))
        assert _actions(found, "results") == {"create"}
        assert found["credentials"] == [{"server": "support", "action": "create"}]
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL
        token = shop.credential().read_text()

        found = _app(shop.stackemic("update", *source))
        assert _actions(found, "plan") == {"keep"}
        assert shop.credential().read_text() == token
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL

        found = _app(shop.stackemic("uninstall", "--yes", "--json"))
        assert _actions(found, "results") == {"remove"}
        assert shop.entry(ENTRY) is None
        assert not list(shop.credentials.rglob("*.json"))
        # The app itself stays installed.
        assert "shop" in shop.stackemic("tool", "list").stdout
