"""One application uses the packaged Orbits through HTTP, MCP, and the CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite
from stackemic.orbits import OrbitRequest
from stackemic.orbits.commands import Commands
from stackemic.orbits.files import Files
from stackemic.orbits.git import Git
from stackemic.orbits.projects import Projects
from stackemic.tooling.testing.helpers import LifespanTestClient
from typer.testing import CliRunner

pytestmark = pytest.mark.integration


class Overview(Stack(BaseModel)):  # type: ignore[misc]
    """Describe the workspace with every packaged Orbit."""

    __route__ = "overview"

    @GET("workspace", auth=False)
    async def workspace(self, tree: str = ".") -> dict[str, Any]:
        """Describe one tree of the workspace."""
        orbits = self.ctx.orbits
        graph = await orbits.projects.graph()
        return {
            "branch": await orbits.git.current_branch(),
            "files": list(await orbits.files.files()),
            "projects": [project.id for project in graph.projects],
            "version": (await orbits.commands.run(["git", "--version"])).stdout.split()[1],
        }


def _repository(folder: Path, branch: str) -> None:
    folder.mkdir(parents=True)
    for arguments in (["init", "-b", branch], ["add", "."]):
        subprocess.run(["git", *arguments], cwd=folder, check=True, capture_output=True)
    (folder / f"{branch}.txt").write_text("x\n", encoding="utf-8")


def _app(tmp_path: Path, workspace: Any = None) -> Stackemic:
    return Stackemic(
        "packaged-orbits",
        stacks=[Overview],
        orbits=[Git(workspace), Commands(workspace), Files(workspace), Projects(workspace)],
        adapters=[FastAPIAdapter(), FastMCPAdapter(), TyperAdapter()],
        database=SQLite(str(tmp_path / "app.db")),
        project_root=tmp_path / "work",
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


def _over_http(app: Stackemic, **arguments: str) -> dict[str, Any]:
    with LifespanTestClient(app.app) as http:
        return http.get("/overview/workspace", params=arguments).json()


async def _over_mcp(app: Stackemic, **arguments: str) -> dict[str, Any]:
    async with app.mcp.client("default") as client:
        tools = await client.list_tools()
        result = await client.call_tool(tools[0].name, arguments)
    return result.structured_content


def _over_cli(app: Stackemic, **arguments: str) -> dict[str, Any]:
    options = [part for name, value in arguments.items() for part in (f"--{name}", value)]
    result = CliRunner().invoke(
        app.cli.applications["default"], ["overview", "workspace", *options]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


async def test_every_transport_gives_the_same_answer(tmp_path: Path) -> None:
    _repository(tmp_path / "work", "main")
    app = _app(tmp_path)
    app.fastmcp.server("default", endpoints={"Overview.workspace": {}}, access="public")
    app.typer.application("default", endpoints={"Overview.workspace": {}}, access="public")

    answer = await _over_mcp(app)
    assert (answer["branch"], answer["files"], answer["projects"]) == (
        "main",
        ["main.txt"],
        ["root"],
    )
    assert _over_cli(app) == _over_http(app) == answer


async def test_a_workspace_function_reads_the_arguments_on_every_transport(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    for name in ("one", "two"):
        _repository(tmp_path / "work" / name, name)

    def tree(request: OrbitRequest) -> Path:
        return request.app.project_root / request.payload["tree"]

    app = _app(tmp_path, tree)
    app.fastmcp.server("default", endpoints={"Overview.workspace": {}}, access="public")
    app.typer.application("default", endpoints={"Overview.workspace": {}}, access="public")

    for name in ("one", "two"):
        assert (await _over_mcp(app, tree=name))["files"] == [f"{name}.txt"]
        assert _over_cli(app, tree=name)["branch"] == name
        assert _over_http(app, tree=name)["branch"] == name


class Trees(Stack(BaseModel)):  # type: ignore[misc]
    """Read two repositories in one request."""

    __route__ = "trees"

    @GET("branches", auth=False)
    async def branches(self) -> dict[str, Any]:
        git = self.ctx.orbits.git
        return {
            "branches": [await git.at(name).current_branch() for name in ("one", "two")],
            "timeout": git.at("one").sync._git.commands.timeout,
        }

    @GET("blocking", auth=False)
    def blocking(self) -> dict[str, Any]:
        git = self.ctx.orbits.git
        return {
            "branches": [git.at(name).sync.current_branch() for name in ("one", "two")],
            "timeout": git.at("two").sync._git.commands.timeout,
        }


@pytest.mark.parametrize("path", ["/trees/branches", "/trees/blocking"])
def test_one_request_reads_two_repositories(tmp_path: Path, path: str) -> None:
    for name in ("one", "two"):
        _repository(tmp_path / "work" / name, name)
    app = Stackemic(
        "two-repositories",
        stacks=[Trees],
        orbits=[Git(), Commands(timeout=7)],
        adapters=[FastAPIAdapter()],
        database=SQLite(str(tmp_path / "app.db")),
        project_root=tmp_path / "work",
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )

    with LifespanTestClient(app.app) as http:
        assert http.get(path).json() == {"branches": ["one", "two"], "timeout": 7}


class Repositories(Stack(BaseModel)):  # type: ignore[misc]
    """Describe the repositories that one request names."""

    __route__ = "repositories"

    @GET("history", auth=False)
    async def history(self, first: str, second: str) -> dict[str, Any]:
        """Describe two repositories."""
        described = {}
        for name in (first, second):
            git = self.ctx.orbits.git.at(name)
            graph = await self.ctx.orbits.projects.at(name).graph()
            described[name] = {
                "branch": await git.current_branch(),
                "tags": [tag.name for tag in await git.tags()],
                "changed": [
                    change.path
                    for commit in await git.log(changes=True, limit=None)
                    for change in commit.changes
                ],
                "projects": [project.id for project in graph.projects],
            }
        return described


async def test_one_request_reads_two_repositories_on_http_and_mcp(tmp_path: Path) -> None:
    for name in ("one", "two"):
        folder = tmp_path / "work" / name
        _repository(folder, name)
        for arguments in (["add", "."], ["commit", "-m", name], ["tag", f"v-{name}"]):
            identity = ["-c", "user.name=Tester", "-c", "user.email=test@example.com"]
            subprocess.run(
                ["git", *identity, *arguments], cwd=folder, check=True, capture_output=True
            )
    app = Stackemic(
        "two-histories",
        stacks=[Repositories],
        orbits=[Git(), Projects()],
        adapters=[FastAPIAdapter(), FastMCPAdapter()],
        database=SQLite(str(tmp_path / "app.db")),
        project_root=tmp_path / "work",
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    app.fastmcp.server("default", endpoints={"Repositories.history": {}}, access="public")
    expected = {
        name: {
            "branch": name,
            "tags": [f"v-{name}"],
            "changed": [f"{name}.txt"],
            "projects": ["root"],
        }
        for name in ("one", "two")
    }

    assert await _over_mcp(app, first="one", second="two") == expected
    with LifespanTestClient(app.app) as http:
        answer = http.get("/repositories/history", params={"first": "one", "second": "two"})
    assert answer.json() == expected
