"""Writes of the Git client stay in their scope and change nothing when they are refused."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest
from stackemic.orbits import PathScope
from stackemic.orbits.commands import SyncCommandClient
from stackemic.orbits.git import (
    CommitAttribution,
    GitArgumentError,
    GitChange,
    GitError,
    GitMerge,
    GitPatch,
    GitScopeError,
    GitTimeoutError,
    SyncGitClient,
)
from stackemic.orbits.git.patches import moved_paths

from .repositories import git, write


@pytest.fixture
def scoped(repo: Path) -> SyncGitClient:
    """A client of the whole repository that cannot touch ``outside``."""
    return SyncGitClient(repo).within(PathScope(repo, excluded=(Path("outside"),)))


# Commits


def test_commit_of_paths_leaves_the_other_changes(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    write(repo / "outside" / "x.txt", "x2\n")

    commit = SyncGitClient(repo / "inside").commit("change é\n\nwhy", paths=["a.txt"])

    assert (commit.subject, commit.body) == ("change é", "why")
    assert commit.id == git(repo, "rev-parse", "HEAD").strip()
    assert git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["inside/a.txt"]
    assert git(repo, "diff", "--name-only").split() == ["outside/x.txt"]


def test_commit_of_all_changes_takes_new_and_deleted_files_of_the_scope(
    repo: Path, scoped: SyncGitClient
) -> None:
    (repo / "inside" / "a.txt").unlink()
    write(repo / "inside" / "café.txt", "n\n")
    write(repo / "outside" / "x.txt", "x2\n")

    scoped.commit("all", all_changes=True)

    names = git(repo, "show", "--name-only", "--format=", "-z", "HEAD").strip("\x00").split("\x00")
    assert sorted(names) == ["inside/a.txt", "inside/café.txt"]
    assert git(repo, "diff", "--name-only").split() == ["outside/x.txt"]


def test_a_commit_is_refused_when_the_index_holds_a_path_outside_the_scope(
    repo: Path, scoped: SyncGitClient
) -> None:
    git(repo, "mv", "outside/x.txt", "inside/x.txt")
    write(repo / "inside" / "a.txt", "a2\n")
    head, index = git(repo, "rev-parse", "HEAD"), git(repo, "diff", "--cached")

    with pytest.raises(GitScopeError, match="outside/x.txt"):
        scoped.commit("move", all_changes=True)

    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "diff", "--cached") == index


def test_a_commit_of_a_path_outside_the_scope_stages_nothing(
    repo: Path, scoped: SyncGitClient
) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    write(repo / "outside" / "x.txt", "x2\n")

    with pytest.raises(GitScopeError):
        scoped.commit("both", paths=["inside/a.txt", "outside/x.txt"])
    assert git(repo, "diff", "--cached", "--name-only") == ""


def test_commit_errors(repo: Path) -> None:
    client = SyncGitClient(repo)
    with pytest.raises(GitError, match="nothing to commit"):
        client.commit("empty")
    with pytest.raises(GitArgumentError, match="message is empty"):
        client.commit(" ")
    with pytest.raises(GitArgumentError, match="not both"):
        client.commit("x", paths=["inside/a.txt"], all_changes=True)
    assert client.commit("empty", allow_empty=True).subject == "empty"


# Attribution

BOTH = CommitAttribution(notice="Generated with Example", co_author="Example <e@example.com>")
TRAILER = "Co-authored-by: Example <e@example.com>"


def test_attribution_adds_nothing_by_default(repo: Path) -> None:
    assert CommitAttribution().apply("feat: core") == "feat: core"
    assert SyncGitClient(repo).commit("feat: core", allow_empty=True).body == ""


def test_attribution_is_in_the_commit(repo: Path) -> None:
    commit = SyncGitClient(repo).commit("feat: core", allow_empty=True, attribution=BOTH)
    assert commit.body == f"Generated with Example\n\n{TRAILER}"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("feat: core", f"feat: core\n\nGenerated with Example\n\n{TRAILER}"),
        ("feat: a\n\none\ntwo", f"feat: a\n\none\ntwo\n\nGenerated with Example\n\n{TRAILER}"),
        (
            "feat: a\n\nbody\n\nSigned-off-by: A <a@example.com>",
            "feat: a\n\nbody\n\nGenerated with Example\n\n"
            f"Signed-off-by: A <a@example.com>\n{TRAILER}",
        ),
        (f"feat: a\n\n{TRAILER}", f"feat: a\n\nGenerated with Example\n\n{TRAILER}"),
    ],
)
def test_attribution_keeps_the_trailers_last(message: str, expected: str) -> None:
    assert BOTH.apply(message) == expected
    assert BOTH.apply(expected) == expected


def test_attribution_is_one_line() -> None:
    for value in ("", "a\nb"):
        with pytest.raises(ValueError, match="one line"):
            CommitAttribution(notice=value)


# Patches


def test_a_patch_covers_the_scope_and_applies_back_exactly(
    repo: Path, scoped: SyncGitClient
) -> None:
    (repo / "inside" / "raw.bin").write_bytes(b"one\r\n\x00")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "raw")
    git(repo, "config", "diff.noprefix", "true")
    (repo / "inside" / "raw.bin").write_bytes(b"two\r\n\x00\xff")
    write(repo / "outside" / "x.txt", "x2\n")

    patch = scoped.create_patch()
    assert b"outside" not in patch
    git(repo, "checkout", "--", "inside")

    assert scoped.apply_patch(patch).paths == ("inside/raw.bin",)
    assert (repo / "inside" / "raw.bin").read_bytes() == b"two\r\n\x00\xff"


def test_a_patch_of_a_workspace_in_a_repository_applies_there(repo: Path) -> None:
    client = SyncGitClient(repo / "inside")
    write(repo / "inside" / "a.txt", "a2\n")
    patch = client.create_patch(["a.txt"])
    git(repo, "checkout", "--", ".")

    assert client.apply_patch(patch).paths == ("a.txt",)
    assert (repo / "inside" / "a.txt").read_text() == "a2\n"


def test_a_patch_of_the_staged_or_the_unstaged_changes(repo: Path) -> None:
    client = SyncGitClient(repo)
    assert client.create_patch() == b""
    write(repo / "inside" / "a.txt", "staged\n")
    git(repo, "add", ".")
    write(repo / "outside" / "x.txt", "unstaged\n")

    assert b"+staged" in client.create_patch(unstaged=False)
    assert b"+unstaged" not in client.create_patch(unstaged=False)
    assert b"+unstaged" in client.create_patch(staged=False)
    with pytest.raises(GitArgumentError):
        client.create_patch(staged=False, unstaged=False)
    with pytest.raises(GitScopeError):
        SyncGitClient(repo / "inside").create_patch(["../outside/x.txt"])


def test_a_patch_that_writes_outside_the_scope_is_refused(
    repo: Path, scoped: SyncGitClient
) -> None:
    write(repo / "outside" / "x.txt", "x2\n")
    patch = git(repo, "diff").encode()
    git(repo, "checkout", "--", ".")

    for client in (scoped, SyncGitClient(repo / "inside")):
        with pytest.raises(GitScopeError):
            client.apply_patch(patch)
    assert (repo / "outside" / "x.txt").read_text() == "x\n"


@pytest.mark.parametrize("kind", ["rename", "copy"])
def test_a_patch_that_reads_outside_the_scope_is_refused(
    repo: Path, scoped: SyncGitClient, kind: str
) -> None:
    write(repo / "outside" / "sécret.txt", "s\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "accent")
    for name in ("outside/x.txt", '"outside/s\\303\\251cret.txt"'):
        quoted = name.replace('"', "")
        old = f'"a/{quoted}"' if name.startswith('"') else f"a/{name}"
        patch = (
            f"diff --git {old} b/inside/moved.txt\nsimilarity index 100%\n"
            f"{kind} from {name}\n{kind} to inside/moved.txt\n"
        )
        with pytest.raises(GitScopeError):
            scoped.apply_patch(patch.encode())
    assert (repo / "outside" / "sécret.txt").exists()
    assert not (repo / "inside" / "moved.txt").exists()


def test_the_content_of_a_patch_is_not_read_as_a_path(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "-- first\n++ second\nrename from ../x\n")
    git(repo, "commit", "-am", "sql")
    write(repo / "inside" / "a.txt", "++ third\n")
    client = SyncGitClient(repo / "inside")
    patch = client.create_patch()
    assert b"\n--- first\n" in patch
    git(repo, "checkout", "--", ".")

    assert client.apply_patch(patch).paths == ("a.txt",)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses these names")
def test_the_paths_of_a_rename_are_decoded_as_git_writes_them(repo: Path) -> None:
    names = ["plain é.txt", 'quote".txt', "tab\there.txt", "back\\slash.txt"]
    for number, name in enumerate(names):
        write(repo / "inside" / name, f"{number}\n" * 9)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "names")
    for name in names:
        git(repo, "mv", f"inside/{name}", f"inside/moved {name}")
    patch = git(repo, "diff", "--cached", "-M").encode()

    assert moved_paths(patch) == [
        f"inside/{moved}{name}" for name in sorted(names) for moved in ("", "moved ")
    ]


@pytest.mark.parametrize(
    "patch",
    [
        "--- a/outside/x.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n",
        "--- a/inside/a.txt\n+++ b/outside/x.txt\n@@ -1 +1 @@\n-x\n+y\n",
        "--- /dev/null\n+++ b/outside/new.txt\n@@ -0,0 +1 @@\n+n\n",
    ],
)
def test_a_plain_patch_outside_the_scope_is_refused(
    repo: Path, scoped: SyncGitClient, patch: str
) -> None:
    before = git(repo, "status", "--porcelain")
    with contextlib.suppress(GitError):
        applied = scoped.apply_patch(patch.encode())
        assert all(path.startswith("inside/") for path in applied)
    assert (repo / "outside" / "x.txt").read_text() == "x\n"
    assert not (repo / "outside" / "new.txt").exists()
    assert git(repo, "status", "--porcelain") == before


def test_a_patch_that_does_not_apply_is_an_error(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    client = SyncGitClient(repo)
    patch = client.create_patch()
    with pytest.raises(GitError, match="does not apply"):
        client.apply_patch(patch)
    with pytest.raises(GitError):
        client.apply_patch(b"not a patch")


# Branches and merges


def test_branches_are_created_checked_out_and_deleted(repo: Path) -> None:
    client = SyncGitClient(repo)
    created = client.create_branch("feature/one")
    assert (created.name, created.current) == ("feature/one", False)

    client.checkout("feature/one")
    assert client.current_branch() == "feature/one"
    client.commit("ahead", allow_empty=True)
    client.checkout("main")
    with pytest.raises(GitError, match="not fully merged"):
        client.delete_branch("feature/one")
    client.delete_branch("feature/one", force=True)
    assert [branch.name for branch in client.branches()] == ["main"]
    with pytest.raises(GitError):
        client.checkout("feature/one")


def test_checkout_never_restores_a_file_with_the_same_name(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "local edit\n")
    with pytest.raises(GitError):
        SyncGitClient(repo).checkout("inside/a.txt")
    assert (repo / "inside" / "a.txt").read_text() == "local edit\n"


def test_a_merge_reports_its_conflicts_and_can_be_aborted(repo: Path) -> None:
    client = SyncGitClient(repo)
    client.create_branch("clean")
    client.create_branch("conflict")
    client.checkout("conflict")
    write(repo / "inside" / "a.txt", "theirs\n")
    client.commit("theirs", all_changes=True)
    client.checkout("main")
    write(repo / "inside" / "a.txt", "ours\n")
    client.commit("ours", all_changes=True)

    assert client.merge("clean") == GitMerge(merged=True)
    assert client.merge("conflict") == GitMerge(merged=False, conflicts=("inside/a.txt",))
    client.abort_merge()
    assert client.status() == ()
    with pytest.raises(GitError):
        client.merge("absent")
    with pytest.raises(GitError):
        client.abort_merge()


@pytest.mark.parametrize(
    "name",
    ["", "-bad", "bad name", "bad..name", "bad@{name", "bad.lock", ".hidden", "a/.hidden"]
    + ["a/x.lock", "ends.", "@", "HEAD", "tab\there", "bell\x07", "a//b", "/a", "a/"],
)
def test_a_branch_name_that_git_refuses_is_refused(repo: Path, name: str) -> None:
    client = SyncGitClient(repo)
    for call in (client.create_branch, client.checkout, client.merge, client.delete_branch):
        with pytest.raises(GitArgumentError):
            call(name)


# Worktrees


def test_worktrees_are_created_listed_and_removed(repo: Path) -> None:
    client = SyncGitClient(repo, worktrees="../trees")
    created = client.create_worktree("feature/tree", "one")

    assert created.path == repo.parent / "trees" / "one"
    assert created.branch == "feature/tree"
    assert [item.path for item in client.worktrees()] == [repo, created.path]
    with pytest.raises(GitError):
        client.delete_branch("feature/tree", force=True)
    client.remove_worktree("one")
    assert not created.path.exists()
    client.delete_branch("feature/tree")


def test_a_worktree_takes_an_existing_branch(repo: Path) -> None:
    git(repo, "branch", "existing")
    client = SyncGitClient(repo, worktrees="../trees")
    assert client.create_worktree("existing", "existing").branch == "existing"


def test_a_refused_worktree_creates_no_branch(repo: Path) -> None:
    write(repo.parent / "trees" / "busy" / "keep.txt", "keep\n")
    client = SyncGitClient(repo, worktrees="../trees")

    with pytest.raises(GitError, match="not empty"):
        client.create_worktree("feature/busy", "busy")
    with pytest.raises(GitError, match="does not exist: absent"):
        client.create_worktree("feature/busy", "free", start="absent")
    for path in ("../elsewhere", repo, "."):
        with pytest.raises(GitScopeError, match="outside the worktrees folder"):
            client.create_worktree("feature/busy", path)
        with pytest.raises(GitScopeError):
            client.remove_worktree(path, force=True)
    assert [branch.name for branch in client.branches()] == ["main"]


def test_worktrees_stay_in_the_workspace_by_default(repo: Path) -> None:
    client = SyncGitClient(repo)
    with pytest.raises(GitScopeError):
        client.create_worktree("feature", "../feature")
    assert client.create_worktree("feature", "trees/feature").path == repo / "trees" / "feature"


def test_removal_keeps_changed_and_locked_worktrees(repo: Path) -> None:
    client = SyncGitClient(repo, worktrees="../trees")
    folder = client.create_worktree("one", "one").path
    write(folder / "new.txt", "new\n")
    with pytest.raises(GitError):
        client.remove_worktree("one")
    git(repo, "worktree", "lock", str(folder))
    assert client.worktrees()[1].locked is True
    with pytest.raises(GitError):
        client.remove_worktree("one", force=True)
    assert (folder / "new.txt").exists()
    git(repo, "worktree", "unlock", str(folder))
    client.remove_worktree("one", force=True)
    assert not folder.exists()


def test_removal_of_one_worktree_does_not_forget_another(repo: Path) -> None:
    client = SyncGitClient(repo, worktrees="../trees")
    first = client.create_worktree("one", "one").path
    second = client.create_worktree("two", "two").path
    first.rename(first.with_name("moved"))
    client.remove_worktree("two", force=True)

    assert not second.exists()
    assert [(item.branch, item.prunable) for item in client.worktrees()[1:]] == [("one", True)]
    client.prune_worktrees()
    assert len(client.worktrees()) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights")
def test_a_symlink_outside_the_scope_cannot_be_committed(repo: Path) -> None:
    (repo / "outside" / "link.txt").symlink_to(repo / "inside" / "a.txt")
    with pytest.raises(GitScopeError):
        SyncGitClient(repo / "inside").commit("link", paths=[repo / "outside" / "link.txt"])


# Stops


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell hook")
def test_a_stopped_commit_leaves_no_index_lock(repo: Path) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    write(hook, "#!/bin/sh\nsleep 30\n")
    hook.chmod(0o755)
    write(repo / "inside" / "a.txt", "a2\n")
    client = SyncGitClient(repo, commands=SyncCommandClient(repo, timeout=1))

    with pytest.raises(GitTimeoutError, match="longer than 1 seconds"):
        client.run("commit", "--all", "--message=slow")

    assert not (repo / ".git" / "index.lock").exists()


# Repository facts


def _facts(folder: Path) -> tuple[Path, Path | None, bool, Path | None]:
    found = SyncGitClient(folder).repository()
    return (found.root, found.main, found.linked, found.superproject)


def _flags(folder: Path) -> list[tuple[Path, bool, bool]]:
    return [(item.path, item.main, item.bare) for item in SyncGitClient(folder).worktrees()]


def test_a_normal_and_a_linked_worktree_name_the_main_checkout(repo: Path) -> None:
    linked = repo.parent / "linked"
    git(repo, "worktree", "add", "-b", "other", str(linked))

    assert _facts(repo / "inside") == (repo, repo, False, None)
    assert _facts(linked) == (linked, repo, True, None)
    assert _flags(linked) == [(repo, True, False), (linked, False, False)]


def test_a_submodule_and_its_worktree_name_the_submodule_folder(repo: Path) -> None:
    host = repo.parent / "host"
    host.mkdir()
    git(host, "init")
    git(host, "-c", "protocol.file.allow=always", "submodule", "add", str(repo), "dependency")
    module = host / "dependency"
    linked = repo.parent / "module-linked"
    git(module, "worktree", "add", "-b", "other", str(linked))

    assert _facts(module) == (module, module, False, host)
    assert _facts(linked) == (linked, module, True, None)
    assert _flags(module) == [(module, True, False), (linked, False, False)]
    assert _flags(linked) == [(module, True, False), (linked, False, False)]


@pytest.mark.parametrize("name", ["bare.git", "project/.git"])
def test_a_worktree_of_a_bare_repository_has_no_main_checkout(repo: Path, name: str) -> None:
    bare = repo.parent / name
    git(repo.parent, "clone", "--bare", str(repo), str(bare))
    linked = repo.parent / "from-bare"
    git(bare, "worktree", "add", "-b", "other", str(linked))

    assert _facts(linked) == (linked, None, True, None)
    listed = bare.parent if bare.name == ".git" else bare  # Git cuts a last ".git".
    assert _flags(linked) == [(listed, False, True), (linked, False, False)]


def test_a_worktree_can_be_anywhere_when_the_code_says_so(repo: Path) -> None:
    client = SyncGitClient(repo)
    absolute = repo.parent / "absolute"

    created = client.create_worktree("one", absolute, anywhere=True)
    relative = client.create_worktree("two", "../relative", anywhere=True)

    assert (created.path, relative.path) == (absolute, repo.parent / "relative")
    client.remove_worktree(absolute, anywhere=True)
    client.remove_worktree("../relative", anywhere=True)
    assert len(client.worktrees()) == 1


def test_a_new_worktree_tells_whether_it_made_the_branch(repo: Path) -> None:
    git(repo, "branch", "existing")
    client = SyncGitClient(repo, worktrees="../trees")

    assert client.create_worktree("fresh", "fresh").new_branch is True
    assert client.create_worktree("existing", "existing").new_branch is False
    assert [item.new_branch for item in client.worktrees()] == [False, False, False]


def test_a_worktree_whose_folder_is_gone_can_be_removed(repo: Path) -> None:
    client = SyncGitClient(repo, worktrees="../trees")
    folder = client.create_worktree("one", "one").path
    folder.rename(folder.with_name("moved"))

    client.remove_worktree("one")

    assert len(client.worktrees()) == 1


# Three-way patches


def _old_patch(repo: Path, changed: str, later: str) -> bytes:
    """A patch of ``changed``, for a file whose committed text is now ``later``."""
    lines = "".join(f"{number}\n" for number in range(1, 10))
    write(repo / "inside" / "a.txt", lines)
    git(repo, "commit", "-am", "lines")
    write(repo / "inside" / "a.txt", lines.replace("5\n", changed))
    patch = SyncGitClient(repo).create_patch()
    write(repo / "inside" / "a.txt", later)
    git(repo, "commit", "-am", "later")
    return patch


def test_a_three_way_patch_applies_over_a_moved_line(repo: Path) -> None:
    later = "1\n2\n3 new\n4\n5\n6\n7\n8\n9\n"
    patch = _old_patch(repo, "five\n", later)
    client = SyncGitClient(repo)
    with pytest.raises(GitError):
        client.apply_patch(patch)

    assert client.apply_patch(patch, three_way=True) == GitPatch(("inside/a.txt",))
    assert (repo / "inside" / "a.txt").read_text() == later.replace("5\n", "five\n")
    assert git(repo, "diff", "--cached", "--name-only").split() == ["inside/a.txt"]


def test_a_three_way_patch_gives_its_conflicts(repo: Path) -> None:
    patch = _old_patch(repo, "five\n", "1\n2\n3\n4\ncinq\n6\n7\n8\n9\n")
    client = SyncGitClient(repo / "inside")

    result = client.apply_patch(patch, three_way=True)

    assert result == GitPatch(("a.txt",), ("a.txt",))
    assert "<<<<<<<" in (repo / "inside" / "a.txt").read_text()
    with pytest.raises(GitError, match="conflicts that are not resolved"):
        client.apply_patch(patch, three_way=True)


def test_a_three_way_patch_stays_in_the_scope(repo: Path, scoped: SyncGitClient) -> None:
    write(repo / "outside" / "x.txt", "x2\n")
    patch = git(repo, "diff").encode()
    git(repo, "checkout", "--", ".")

    with pytest.raises(GitScopeError):
        scoped.apply_patch(patch, three_way=True)
    with pytest.raises(GitError):
        SyncGitClient(repo).apply_patch(b"not a patch", three_way=True)
    assert (repo / "outside" / "x.txt").read_text() == "x\n"


# A configuration that makes diff relative


@pytest.fixture
def relative(repo: Path) -> SyncGitClient:
    """A client in ``inside``, with ``diff.relative`` set."""
    git(repo, "config", "diff.relative", "true")
    return SyncGitClient(repo / "inside")


def test_a_commit_sees_the_staged_files_outside_the_folder(
    repo: Path, relative: SyncGitClient
) -> None:
    write(repo / "outside" / "x.txt", "x2\n")
    git(repo, "add", "outside")

    with pytest.raises(GitScopeError, match="outside/x.txt"):
        relative.commit("outside")


def test_a_patch_names_paths_of_the_repository(repo: Path, relative: SyncGitClient) -> None:
    write(repo / "inside" / "a.txt", "a2\n")

    assert relative.create_patch().startswith(b"diff --git a/inside/a.txt")


def test_a_merge_conflict_names_a_path_of_the_workspace(
    repo: Path, relative: SyncGitClient
) -> None:
    git(repo, "checkout", "-b", "feature")
    write(repo / "inside" / "a.txt", "feature\n")
    git(repo, "commit", "-am", "feature")
    git(repo, "checkout", "main")
    write(repo / "inside" / "a.txt", "main\n")
    git(repo, "commit", "-am", "main")

    assert relative.merge("feature").conflicts == ("a.txt",)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights")
@pytest.mark.parametrize("absolute", [False, True])
def test_a_commit_of_a_link_to_the_workspace_takes_only_the_link(
    repo: Path, absolute: bool
) -> None:
    (repo / "self").symlink_to(repo, target_is_directory=True)
    write(repo / "inside" / "a.txt", "a2\n")
    client = SyncGitClient(repo)

    client.commit("Add the link", paths=[repo / "self" if absolute else "self"])

    assert client.changes("HEAD~1", "HEAD") == (GitChange("A", "self"),)
