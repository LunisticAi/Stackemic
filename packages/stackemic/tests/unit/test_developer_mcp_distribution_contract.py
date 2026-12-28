from __future__ import annotations

import tomllib
from pathlib import Path

from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()


def test_developer_mcp_is_a_standalone_tooling_distribution() -> None:
    root = Path(__file__).resolve().parents[4]
    package_root = root / "packages/tooling/mcp-server"
    pyproject = tomllib.loads((package_root / "pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["name"] == "stackemic-mcp"
    assert pyproject["project"]["scripts"] == {"stackemic-mcp": "stackemic_mcp.server:main"}
    assert set(pyproject["project"]["dependencies"]) == {
        f"stackemic-core{RELEASE_LINE}",
        f"stackemic-fastmcp{RELEASE_LINE}",
    }
    assert not (root / "packages/stackemic/src/stackemic/tooling/mcp").exists(), (
        "Developer MCP implementation must not live in the core distribution."
    )
