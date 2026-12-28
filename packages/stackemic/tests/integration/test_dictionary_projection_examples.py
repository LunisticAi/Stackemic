"""Focused dictionary-projection checks for the two CLI and MCP project examples.

- ``examples/project_tracker`` keeps zero-configuration CLI/MCP builders and
  proves that CLI help and MCP descriptions are inherited from the domain
  method docstrings instead of copied into endpoint dictionaries.
- ``examples/mcp_cli_entrypoints`` proves the shared ``endpoints`` selection
  list renames its endpoints (``users.identity``) and aliases one argument
  (``person``) for both transports while its documentation stays graph-owned.

Each check runs in its own process, because one process holds one application.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
EXAMPLES_ROOT = REPOSITORY_ROOT / "examples"

_ENTRYPOINTS_HARNESS = """
import asyncio

from typer.testing import CliRunner

from mcp_cli_entrypoints import cli, mcp

assert cli.ENDPOINTS is mcp.ENDPOINTS

runner = CliRunner()

command_help = runner.invoke(cli.cli, ["users", "identity", "--help"])
assert command_help.exit_code == 0, command_help.output
assert "--person" in command_help.output
assert "Return the registered user with this name." in command_help.output

tools = {tool.name: tool for tool in asyncio.run(mcp.mcp.list_tools())}
assert set(tools) == {"users_identity", "users_register"}, sorted(tools)
tool = tools["users_identity"]
assert tool.description == "Return the registered user with this name."
assert list(tool.parameters.get("properties", {})) == ["person"]
print("ENTRYPOINTS-OK")
"""

_TRACKER_HARNESS = """
import asyncio

from typer.testing import CliRunner

from tracker import cli, mcp

runner = CliRunner()
overview = runner.invoke(cli.cli, ["--help"])
assert overview.exit_code == 0, overview.output
for group in ("task", "comment", "tracker"):
    assert group in overview.output

post_help = runner.invoke(cli.cli, ["task", "post", "--help"])
assert post_help.exit_code == 0, post_help.output
assert "Create a task under a project and return the stored row." in post_help.output

tools = {tool.name: tool for tool in asyncio.run(mcp.mcp.list_tools())}
assert {
    "task_post",
    "task_get",
    "task_complete",
    "task_summary",
    "comment_add",
    "comment_for_task",
    "tracker_create_with_project",
} <= set(tools), sorted(tools)
assert tools["task_post"].description == (
    "Create a task under a project and return the stored row."
)
assert tools["tracker_create_with_project"].description == (
    "Create a project and its first task in one transaction."
)
print("TRACKER-OK")
"""


def _run_harness(example: str, harness: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    parts = (str(EXAMPLES_ROOT / example / "src"), environment.get("PYTHONPATH", ""))
    environment["PYTHONPATH"] = os.pathsep.join(part for part in parts if part)
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    return subprocess.run(
        [sys.executable, "-c", harness],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def test_mcp_cli_entrypoints_dictionary_projection(tmp_path: Path) -> None:
    completed = _run_harness("mcp_cli_entrypoints", _ENTRYPOINTS_HARNESS, tmp_path)

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "ENTRYPOINTS-OK" in completed.stdout


def test_project_tracker_inherits_graph_metadata(tmp_path: Path) -> None:
    completed = _run_harness("project_tracker", _TRACKER_HARNESS, tmp_path)

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "TRACKER-OK" in completed.stdout
