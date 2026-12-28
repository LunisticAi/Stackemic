"""Projects are found by their marker, and each path has one owner."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from stackemic import GET, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.projects import (
    Marker,
    Project,
    ProjectClient,
    ProjectConfigurationError,
    ProjectGraph,
    ProjectNotFoundError,
    Projects,
    ProjectSpec,
    SyncProjectClient,
)
from stackemic.tooling.testing.helpers import LifespanTestClient

TOOL = Marker.file(".tool/config.json")


def mark(*folders: Path) -> None:
    for folder in folders:
        (folder / ".tool").mkdir(parents=True)
        (folder / ".tool" / "config.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A root project with the projects ``packages/api`` and ``packages/web``."""
    root = tmp_path.resolve() / "work"
    mark(root, root / "packages" / "api", root / "packages" / "web")
    return root


def test_the_root_is_the_nearest_folder_with_the_marker(root: Path) -> None:
    deep = root / "packages" / "api" / "src"
    deep.mkdir()

    assert SyncProjectClient(deep, marker=TOOL).root() == root / "packages" / "api"
    assert SyncProjectClient(root / "packages", marker=TOOL).root() == root
    assert SyncProjectClient(root, marker=Marker.file("absent.toml")).root() is None
    with pytest.raises(ProjectNotFoundError, match=r"absent\.toml"):
        SyncProjectClient(root, marker=Marker.file("absent.toml")).graph()


def test_the_search_stops_at_a_project_and_skips_folders(root: Path) -> None:
    mark(root / "packages" / "api" / "inner", root / ".hidden", root / "node_modules" / "dep")
    client = SyncProjectClient(root, marker=TOOL)

    assert client.nested_roots() == (root / "packages" / "api", root / "packages" / "web")
    everywhere = SyncProjectClient(root, marker=TOOL, skip=())
    assert root / "node_modules" / "dep" in everywhere.nested_roots()


def test_the_default_marker_is_a_clone_or_a_worktree(tmp_path: Path) -> None:
    (tmp_path / "clone" / ".git").mkdir(parents=True)
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")

    assert SyncProjectClient(tmp_path).nested_roots() == (
        tmp_path.resolve() / "clone",
        tmp_path.resolve() / "tree",
    )


@pytest.mark.parametrize("path", ["", "/etc", "../up", "a/../../b"])
def test_a_marker_is_a_path_in_the_project(path: str) -> None:
    with pytest.raises(ValueError, match="marker"):
        Marker(path)


def test_a_marker_has_a_kind(root: Path) -> None:
    assert Marker.directory(".tool").find(root) == root / ".tool"
    assert Marker.file(".tool").find(root) is None
    assert Marker(".tool").find(root) == root / ".tool"


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions as a normal user"
)
def test_a_folder_that_cannot_be_read_has_no_marker(root: Path) -> None:
    root.chmod(0o000)
    try:
        assert TOOL.find(root) is None
    finally:
        root.chmod(0o755)


def test_the_graph_joins_found_and_declared_projects(root: Path) -> None:
    (root / "docs").mkdir()
    graph = SyncProjectClient(
        root / "packages",
        marker=TOOL,
        projects=[
            ProjectSpec("packages/web", id="web", order=1, tags=("ui",), metadata={"port": 80}),
            ProjectSpec("docs", enabled=False),
        ],
    ).graph()

    assert [project.id for project in graph.projects] == ["root", "web", "docs", "packages/api"]
    assert [project.id for project in graph.enabled] == ["root", "web", "packages/api"]
    web = graph.project("web")
    assert (web.root, web.tags, web.metadata) == (root / "packages/web", ("ui",), {"port": 80})
    assert web.marker == root / "packages" / "web" / ".tool" / "config.json"
    assert graph.project("docs").marker is None
    with pytest.raises(ProjectNotFoundError, match="absent"):
        graph.project("absent")
    declared_only = SyncProjectClient(root, marker=TOOL, discover=False, root_id="main").graph()
    assert [project.id for project in declared_only.projects] == ["main"]


@pytest.mark.parametrize(
    ("specs", "message"),
    [
        ([ProjectSpec("../elsewhere")], "outside the root project"),
        ([ProjectSpec("a"), ProjectSpec("./a", id="b")], "Two projects have the folder"),
        ([ProjectSpec("a", id="x"), ProjectSpec("b", id="x")], "Two projects have the id"),
        ([ProjectSpec("a", id="packages/api")], "Two projects have the id"),
    ],
)
def test_a_wrong_declaration_is_refused(root: Path, specs: list[ProjectSpec], message: str) -> None:
    with pytest.raises(ProjectConfigurationError, match=message):
        SyncProjectClient(root, marker=TOOL, projects=specs).graph()


def test_each_path_has_one_owner(root: Path) -> None:
    graph = ProjectGraph(
        root,
        (
            Project("root", root),
            Project("api", root / "packages" / "api"),
            Project("off", root / "off", enabled=False),
        ),
    )

    def owner(path: str | Path) -> str | None:
        project = graph.project_for(path)
        return project.id if project else None

    assert owner("packages/api/src/new.py") == owner(root / "packages" / "api") == "api"
    assert owner("packages/other.py") == owner("off/x.py") == "root"
    assert owner("../elsewhere") is None
    assert [project.id for project in graph.nested("root")] == ["api"]


def test_a_scope_leaves_out_the_nested_projects(root: Path) -> None:
    graph = SyncProjectClient(root, marker=TOOL).graph()

    alone = graph.scope("root")
    assert alone.contains(root / "readme.md")
    assert not alone.contains(root / "packages" / "api" / "x.py")
    assert graph.scope("root", include_nested=True).contains(root / "packages" / "api" / "x.py")
    part = graph.scope("packages/api", paths=["src"])
    assert part.contains(root / "packages/api/src/x.py")
    assert not part.contains(root / "packages/api/readme.md")


async def test_the_async_client_gives_the_same_graph(root: Path) -> None:
    client = ProjectClient(root, marker=TOOL)
    assert await client.graph() == client.sync.graph()
    assert (await client.root(), await client.nested_roots()) == (
        client.sync.root(),
        client.sync.nested_roots(),
    )


def test_the_orbit_publishes_its_endpoints_on_request(tmp_path: Path, root: Path) -> None:
    app = Stackemic(
        "projects-test",
        orbits=[Projects(marker=TOOL, endpoints=True)],
        project_root=root,
        database=SQLite(str(tmp_path / "app.db")),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    with LifespanTestClient(app.app) as http:
        assert [(item["id"], item["path"]) for item in http.get("/projects").json()] == [
            ("root", "."),
            ("packages/api", "packages/api"),
            ("packages/web", "packages/web"),
        ]
        owner = http.get("/projects/owner", params={"path": "packages/api/x.py"}).json()
        assert owner["id"] == "packages/api"
    assert not Projects().stacks


def test_a_call_can_replace_the_declared_options(root: Path) -> None:
    client = SyncProjectClient(root, marker=TOOL, projects=[ProjectSpec("docs")])

    def ids(**options: object) -> list[str]:
        return [project.id for project in client.graph(**options).projects]

    found = ["packages/api", "packages/web", "root"]
    declared = ids()
    assert sorted(declared) == ["docs", *found]
    assert sorted(ids(projects=[ProjectSpec("tools")])) == [*found, "tools"]
    assert sorted(ids(projects=[])) == found
    assert sorted(ids(discover=False)) == ["docs", "root"]
    assert ids() == declared


def test_an_endpoint_gives_the_projects_of_a_folder(tmp_path: Path, root: Path) -> None:
    class Graphs(Stack(BaseModel)):  # type: ignore[misc]
        __route__ = "graphs"

        @GET("", auth=False)
        async def graph(self) -> list[str]:
            graph = await self.ctx.orbits.projects.at(root).graph(
                projects=[ProjectSpec("docs")], discover=False
            )
            return [project.id for project in graph.projects]

    app = Stackemic(
        "projects-at",
        stacks=[Graphs],
        orbits=[Projects(marker=TOOL)],
        project_root=tmp_path,
        database=SQLite(str(tmp_path / "app.db")),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    with LifespanTestClient(app.app) as http:
        assert http.get("/graphs").json() == ["root", "docs"]
