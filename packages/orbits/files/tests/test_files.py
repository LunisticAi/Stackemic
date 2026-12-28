"""File lists follow Git in a repository and the folder everywhere else."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from stackemic import SchemaManagementConfig, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits import PathScope
from stackemic.orbits.files import FileClient, Files, FileScopeError, FilesError, SyncFileClient
from stackemic.orbits.git import GitError
from stackemic.tooling.testing.helpers import LifespanTestClient

symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights")


def git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)


def write(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x\n", encoding="utf-8")


@pytest.fixture(params=["folder", "repository"])
def workspace(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """The same files, once without Git and once in a repository."""
    root = tmp_path.resolve() / "work"
    write(root, "readme.md", "src/app.py", "src/deep/er/x.py", ".env", "src/.cache/y")
    write(root, "node_modules/a/index.js")
    (root / "empty").mkdir()
    if request.param == "repository":
        git(root, "init")
        git(root, "add", "readme.md", "src")
    return root


def test_files_and_folders_are_the_same_with_and_without_git(workspace: Path) -> None:
    client = SyncFileClient(workspace)

    assert client.files(skip=["node_modules"]) == ("readme.md", "src/app.py", "src/deep/er/x.py")
    assert client.directories(skip=["node_modules"]) == (".", "src", "src/deep", "src/deep/er")
    assert client.file_map(skip=["node_modules"]) == {
        ".": ("readme.md",),
        "src": ("src/app.py",),
        "src/deep": (),
        "src/deep/er": ("src/deep/er/x.py",),
    }
    assert client.files(include_hidden=True) == (
        ".env",
        "node_modules/a/index.js",
        "readme.md",
        "src/.cache/y",
        "src/app.py",
        "src/deep/er/x.py",
    )


def test_a_folder_limits_the_list(workspace: Path) -> None:
    client = SyncFileClient(workspace)

    assert client.files("src/deep") == ("src/deep/er/x.py",)
    assert client.files(workspace / "src" / ".cache") == ("src/.cache/y",)
    assert client.directories("src/deep") == ("src/deep", "src/deep/er")
    assert client.file_map("empty") == {"empty": ()}
    with pytest.raises(FilesError, match="not a folder: absent"):
        client.files("absent")
    with pytest.raises(FileScopeError, match="outside the scope"):
        client.files("..")


def test_a_scope_limits_the_list(workspace: Path) -> None:
    client = SyncFileClient(workspace)
    excluded = client.within(PathScope(workspace, excluded=(Path("src/deep"),)))
    included = client.within(PathScope(workspace, included=(Path("src/deep/er"),)))

    assert excluded.files("src") == ("src/app.py",)
    assert included.files() == ("src/deep/er/x.py",)
    with pytest.raises(FileScopeError):
        excluded.files("src/deep")
    with pytest.raises(FileScopeError):
        client.within(PathScope(workspace.parent))


@symlinks
def test_a_link_stays_in_its_own_folder_and_is_not_followed(workspace: Path) -> None:
    (workspace / "src" / "file-link").symlink_to(workspace / "readme.md")
    (workspace / "src" / "folder-link").symlink_to(workspace / "src" / "deep")

    assert SyncFileClient(workspace).file_map("src")["src"] == (
        "src/app.py",
        "src/file-link",
        "src/folder-link",
    )


def test_skip_is_a_collection(workspace: Path) -> None:
    with pytest.raises(TypeError, match="collection"):
        SyncFileClient(workspace).files(skip="src")


def test_git_decides_what_is_ignored_and_deleted_files_are_left_out(tmp_path: Path) -> None:
    git(tmp_path, "init")
    write(tmp_path, "a.py", "gone.py", "out/built.js")
    (tmp_path / ".gitignore").write_text("out/\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    (tmp_path / "gone.py").unlink()

    assert SyncFileClient(tmp_path).files() == ("a.py",)
    # The repository ignores this whole workspace, so Git has nothing to say about it.
    assert SyncFileClient(tmp_path / "out").files() == ("built.js",)


def test_an_empty_repository_has_no_files(tmp_path: Path) -> None:
    git(tmp_path, "init")
    assert SyncFileClient(tmp_path).files() == ()
    assert SyncFileClient(tmp_path).directories() == (".",)


def test_a_git_failure_is_an_error_and_not_a_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "a.py")
    monkeypatch.setenv("PATH", os.devnull)
    assert SyncFileClient(tmp_path).files() == ("a.py",)
    (tmp_path / ".git").mkdir()
    with pytest.raises(GitError, match="cannot start"):
        SyncFileClient(tmp_path).files()


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions as a normal user"
)
def test_a_folder_that_cannot_be_read_is_an_error_until_it_is_skipped(tmp_path: Path) -> None:
    write(tmp_path, "a.py", "locked/b.py")
    (tmp_path / "locked").chmod(0o000)
    try:
        with pytest.raises(FilesError, match="cannot be read: locked"):
            SyncFileClient(tmp_path).files()
        assert SyncFileClient(tmp_path).files(skip=["locked"]) == ("a.py",)
    finally:
        (tmp_path / "locked").chmod(0o755)


async def test_the_async_client_gives_the_same_lists(workspace: Path) -> None:
    client = FileClient(workspace)
    assert await client.files() == client.sync.files()
    assert await client.file_map() == client.sync.file_map()
    scope = PathScope(workspace, excluded=(Path("src"),))
    assert await client.within(scope).directories() == client.sync.within(scope).directories()


def test_the_orbit_publishes_its_endpoints_on_request(tmp_path: Path, workspace: Path) -> None:
    app = Stackemic(
        "files-test",
        orbits=[Files(endpoints=True)],
        project_root=workspace,
        database=SQLite(str(tmp_path / "app.db")),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    with LifespanTestClient(app.app) as http:
        assert http.get("/files", params={"folder": "src"}).json() == [
            "src/app.py",
            "src/deep/er/x.py",
        ]
        assert http.get("/files/directories", params={"folder": "src/deep"}).json() == [
            "src/deep",
            "src/deep/er",
        ]
        assert http.get("/files", params={"folder": "../.."}).status_code == 403
    assert not Files().stacks
