"""The Git Orbit in an application: the context, the endpoints, and the shared policy."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from stackemic import GET, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.commands import Commands
from stackemic.orbits.git import Git, GitClient, SyncGitClient
from stackemic.tooling.testing.helpers import LifespanTestClient

from .repositories import git, write


class Report(Stack(BaseModel)):  # type: ignore[misc]
    """An endpoint of an application that uses Git."""

    __route__ = "report"

    @GET("changed")
    async def changed(self) -> list[str]:
        """List the changed files."""
        return [entry.path for entry in await self.ctx.orbits.git.status()]

    @GET("changed-sync")
    def changed_sync(self) -> list[str]:
        """List the changed files from synchronous code."""
        return [entry.path for entry in self.ctx.orbits.git.sync.status()]


def client(tmp_path: Path, repo: Path, *orbits: Any) -> LifespanTestClient:
    app = Stackemic(
        "git-test",
        stacks=[Report],
        orbits=list(orbits),
        project_root=repo,
        database=SQLite(str(tmp_path / "app.db")),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    return LifespanTestClient(app.app)


def test_endpoints_use_git_from_the_context(tmp_path: Path, repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    with client(tmp_path, repo, Git()) as http:
        assert http.get("/report/changed").json() == ["inside/a.txt"]
        assert http.get("/report/changed-sync").json() == ["inside/a.txt"]
        assert http.get("/git/status").status_code == 404


def test_the_read_endpoints_are_published_on_request(tmp_path: Path, repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    with client(tmp_path, repo, Git(endpoints=True)) as http:
        assert http.get("/git/branch").json() == "main"
        assert http.get("/git/status").json() == [
            {"path": "inside/a.txt", "index": " ", "worktree": "M", "previous_path": None}
        ]
        assert http.get("/git/changes").json()[0]["status"] == "M"
        assert "+a2" in http.get("/git/diff", params={"path": "inside/a.txt"}).json()
        assert http.get("/git/log", params={"limit": 1}).json()[0]["subject"] == "base"
        assert http.get("/git/branches").json()[0]["name"] == "main"
        assert http.get("/git/worktrees").json()[0]["path"] == str(repo)
        refused = http.get("/git/diff", params={"base": "--output=x"})
        assert (refused.status_code, refused.json()["detail"]["code"]) == (
            422,
            "git_argument_invalid",
        )
        assert http.get("/git/diff", params={"path": "../x"}).status_code == 403
        assert http.post("/git/commits", json={"message": "x"}).status_code in (404, 405)


def test_the_write_endpoints_have_their_own_option(tmp_path: Path, repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    with client(tmp_path, repo, Git(write_endpoints=True)) as http:
        assert http.get("/git/status").status_code == 404
        made = http.post("/git/commits", json={"message": "from http", "paths": ["inside/a.txt"]})
        assert made.json()["subject"] == "from http"
        assert http.post("/git/branches", json={"name": "next"}).json()["name"] == "next"
        assert http.post("/git/checkout", json={"branch": "next"}).status_code < 300
        assert http.post("/git/merge", json={"branch": "main"}).json()["merged"] is True
        tree = http.post("/git/worktrees", json={"branch": "tree", "path": "trees/one"})
        assert tree.json()["branch"] == "tree"
    assert git(repo, "branch", "--show-current").strip() == "next"


def test_a_failure_is_an_error_response_and_not_an_empty_list(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    with client(tmp_path, folder, Git()) as http:
        answer = http.get("/report/changed")
        assert (answer.status_code, answer.json()["detail"]["code"]) == (404, "not_a_repository")


def test_git_uses_the_limits_of_the_commands_orbit(tmp_path: Path, repo: Path) -> None:
    with client(tmp_path, repo, Git(), Commands(output_limit=1)) as http:
        write(repo / "inside" / "a.txt", "a2\n")
        assert "output" in http.get("/report/changed").json()["detail"]["code"]


def test_the_async_client_has_each_method_of_the_sync_client() -> None:
    def public(kind: type) -> set[str]:
        return {
            name
            for name, member in inspect.getmembers(kind)
            if inspect.isfunction(member) and not name.startswith("_")
        }

    assert public(GitClient) == public(SyncGitClient)
    assert not public(GitClient) & set(dir(dict))


async def test_the_async_client_works_without_an_application(repo: Path) -> None:
    client = GitClient(repo)
    assert await client.current_branch() == "main"
    assert await client.tracked_files() == client.sync.tracked_files()


def test_the_orbit_requires_the_git_program() -> None:
    assert [plugin.name for plugin in Git().plugins] == ["program-git"]
