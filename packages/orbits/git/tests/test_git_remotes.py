"""Remotes, tags, init, and detached checkout of the Git client."""

from __future__ import annotations

from pathlib import Path

import pytest
from stackemic.orbits.git import (
    GitArgumentError,
    GitError,
    GitRemote,
    GitRemoteRef,
    SyncGitClient,
)

from .repositories import git, write


@pytest.fixture
def remote(repo: Path) -> Path:
    """A bare repository that is ``origin`` of ``repo``."""
    bare = repo.parent / "remote.git"
    git(repo.parent, "init", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    return bare


def _head(folder: Path, revision: str = "HEAD") -> str:
    return git(folder, "rev-parse", revision).strip()


def test_remotes_give_both_addresses(repo: Path, remote: Path) -> None:
    git(repo, "remote", "set-url", "--push", "origin", "push-address")

    assert SyncGitClient(repo).remotes() == (GitRemote("origin", str(remote), "push-address"),)


def test_push_sends_the_branch_and_can_set_the_upstream(repo: Path, remote: Path) -> None:
    client = SyncGitClient(repo)

    client.push(set_upstream=True)
    git(repo, "branch", "other")
    client.push("other")

    assert _head(remote, "main") == _head(remote, "other") == _head(repo)
    assert [(item.name, item.upstream) for item in client.branches() if not item.remote] == [
        ("main", "origin/main"),
        ("other", None),
    ]


def test_a_refused_push_and_a_push_without_a_branch_raise(repo: Path, remote: Path) -> None:
    client = SyncGitClient(repo)
    client.push()
    git(repo, "commit", "--amend", "-m", "rewritten")
    with pytest.raises(GitError):
        client.push()
    git(repo, "checkout", "--detach")
    with pytest.raises(GitArgumentError, match="No branch is checked out"):
        client.push()


def test_fetch_gets_a_branch_and_an_absent_ref_raises(repo: Path, remote: Path) -> None:
    client = SyncGitClient(repo)
    client.push()
    copy = repo.parent / "copy"
    git(repo.parent, "clone", str(remote), str(copy))
    write(repo / "inside" / "a.txt", "a2\n")
    git(repo, "commit", "-am", "more")
    client.push()

    other = SyncGitClient(copy)
    other.fetch("origin", ["main"])

    assert other.resolve_commit("FETCH_HEAD") == _head(repo)
    with pytest.raises(GitError):
        other.fetch("origin", ["absent"])
    with pytest.raises(GitArgumentError, match="depth"):
        other.fetch(depth=0)
    with pytest.raises(TypeError, match="not one string"):
        other.fetch("origin", "main")


def test_tags_name_their_commit(repo: Path) -> None:
    git(repo, "tag", "light")
    git(repo, "tag", "-a", "noted", "-m", "noted")
    git(repo, "tag", "blob", _head(repo, "HEAD:inside/a.txt"))

    tags = {tag.name: tag for tag in SyncGitClient(repo).tags()}

    head = _head(repo)
    assert (tags["light"].commit, tags["light"].annotated) == (head, False)
    assert (tags["noted"].commit, tags["noted"].annotated) == (head, True)
    assert tags["noted"].created_at is not None and tags["noted"].created_at.tzinfo
    assert (tags["blob"].commit, tags["blob"].created_at) == (None, None)


def test_remote_refs_give_the_commit_of_an_annotated_tag(repo: Path, remote: Path) -> None:
    git(repo, "tag", "-a", "noted", "-m", "noted")
    git(repo, "push", "origin", "main", "noted")
    client = SyncGitClient(repo)

    assert client.remote_refs(names=["refs/tags/noted"]) == (
        GitRemoteRef("refs/tags/noted", _head(repo)),
    )
    assert {item.name for item in client.remote_refs()} >= {"refs/heads/main", "refs/tags/noted"}
    assert client.remote_refs(names=["absent"]) == ()


def test_one_commit_of_an_address_fills_a_new_repository(repo: Path, remote: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    git(repo, "commit", "-am", "more")
    git(repo, "push", "origin", "main")
    git(remote, "config", "uploadpack.allowReachableSHA1InWant", "true")
    folder = repo.parent / "new"
    folder.mkdir()
    client = SyncGitClient(folder)

    client.init("work")
    assert client.current_branch() == "work"
    client.fetch(remote.as_uri(), [_head(repo)], depth=1)
    client.checkout("FETCH_HEAD", detach=True)

    assert client.current_branch() is None
    assert client.resolve_commit() == _head(repo)
    assert [commit.id for commit in client.log()] == [_head(repo)]


@pytest.mark.parametrize(
    "call",
    [
        lambda client, value: client.fetch(value),
        lambda client, value: client.fetch("origin", [value]),
        lambda client, value: client.push(value),
        lambda client, value: client.push(remote=value),
        lambda client, value: client.remote_refs(value),
        lambda client, value: client.remote_refs(names=[value]),
        lambda client, value: client.init(value),
        lambda client, value: client.checkout(value, detach=True),
    ],
)
def test_a_value_that_git_could_read_as_an_option_is_refused(repo: Path, call) -> None:
    with pytest.raises(GitArgumentError):
        call(SyncGitClient(repo), "--upload-pack=x")


def test_init_forgets_the_repository_that_held_the_folder(repo: Path) -> None:
    folder = repo / "nested"
    folder.mkdir()
    client = SyncGitClient(folder)
    assert client.root() == repo

    client.init()

    assert client.root() == folder


def test_a_name_with_a_line_separator_stays_one_name(repo: Path) -> None:
    name = "one\N{LINE SEPARATOR}two"
    git(repo, "tag", name)
    git(repo, "branch", name)
    client = SyncGitClient(repo)

    assert [tag.name for tag in client.tags()] == [name]
    assert name in [branch.name for branch in client.branches()]
