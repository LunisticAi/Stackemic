"""Reads of the Git client: exact values, and an error for each failure."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from stackemic.orbits import PathScope
from stackemic.orbits.commands import (
    CommandNotFoundError,
    CommandOutputLimitError,
    CommandTimeoutError,
    SyncCommandClient,
)
from stackemic.orbits.git import (
    GitArgumentError,
    GitChange,
    GitClient,
    GitError,
    GitOutputLimitError,
    GitScopeError,
    GitStatus,
    GitTimeoutError,
    GitUnavailableError,
    NotARepositoryError,
    SyncGitClient,
)

from .repositories import git, write

symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights")


def test_repository_facts(repo: Path) -> None:
    client = SyncGitClient(repo / "inside")

    assert client.is_repository() is True
    assert client.root() == repo
    assert client.current_branch() == "main"
    head = git(repo, "rev-parse", "HEAD").strip()
    assert client.resolve_commit() == client.resolve_commit(head[:10]) == head
    assert client.resolve_commit("absent") is None
    assert client.resolve_commit("0" * 39 + "1") is None
    git(repo, "checkout", "--detach")
    assert client.current_branch() is None


def test_a_folder_without_a_repository_is_an_error_for_each_read(tmp_path: Path) -> None:
    client = SyncGitClient(tmp_path)

    assert client.is_repository() is False
    for read in (
        client.root,
        client.current_branch,
        client.resolve_commit,
        client.tracked_files,
        client.status,
        client.changes,
        client.diff,
        client.log,
        client.branches,
        client.worktrees,
        lambda: client.ignored(["a"]),
        lambda: client.read_file("a"),
    ):
        with pytest.raises(NotARepositoryError):
            read()


def test_a_repository_before_its_first_commit(tmp_path: Path) -> None:
    git(tmp_path, "init")
    write(tmp_path / "a.txt", "a\n")
    client = SyncGitClient(tmp_path)

    assert (client.current_branch(), client.resolve_commit(), client.log()) == ("main", None, ())
    assert client.last_commit() is None
    assert client.status() == (GitStatus("a.txt", "?", "?"),)
    commit = client.commit("first", all_changes=True)
    assert (commit.subject, commit.parents) == ("first", ())


def test_file_lists_are_relative_to_the_workspace(repo: Path) -> None:
    write(repo / ".gitignore", "*.log\n")
    write(repo / "inside" / "new.txt", "n\n")
    write(repo / "inside" / "debug.log", "d\n")
    whole, inside = SyncGitClient(repo), SyncGitClient(repo / "inside")

    assert whole.tracked_files() == ("inside/a.txt", "outside/x.txt")
    assert whole.untracked_files() == (".gitignore", "inside/new.txt")
    assert whole.ignored_files() == ("inside/debug.log",)
    assert inside.tracked_files() == ("a.txt",)
    assert inside.untracked_files() == ("new.txt",)
    assert inside.ignored_files() == ("debug.log",)
    assert (inside.is_tracked("a.txt"), inside.is_tracked("new.txt")) == (True, False)
    assert whole.ignored(["inside/debug.log", "inside/a.txt", "absent.log"]) == {
        "inside/debug.log",
        "absent.log",
    }
    assert whole.ignored([":(top)x.log", ":!inside", "*"]) == {":(top)x.log"}
    assert whole.ignored(["inside/a.txt"]) == whole.ignored([]) == frozenset()


def test_another_repository_in_a_folder_is_not_a_file(repo: Path) -> None:
    for name in ("module", "nested"):
        write(repo / name / "f.txt", "f\n")
        git(repo / name, "init")
        git(repo / name, "add", ".")
        git(repo / name, "commit", "-m", "inner")
    git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "module")
    client = SyncGitClient(repo)

    assert client.tracked_files() == ("inside/a.txt", "outside/x.txt")
    assert client.untracked_files() == ()


def test_status_gives_the_index_and_the_folder(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "changed\n")
    git(repo, "mv", "outside/x.txt", "outside/y.txt")
    write(repo / "inside" / "naïve file.txt", "n\n")

    assert set(SyncGitClient(repo).status()) == {
        GitStatus("inside/a.txt", " ", "M"),
        GitStatus("outside/y.txt", "R", " ", "outside/x.txt"),
        GitStatus("inside/naïve file.txt", "?", "?"),
    }
    assert {entry.path for entry in SyncGitClient(repo / "inside").status()} == {
        "a.txt",
        "naïve file.txt",
    }


def test_changes_and_diff_compare_the_same_revisions(repo: Path) -> None:
    git(repo, "checkout", "-b", "feature")
    write(repo / "inside" / "a.txt", "feature\n")
    git(repo, "commit", "-am", "feature")
    client = SyncGitClient(repo)

    assert client.changes("main", "feature") == (GitChange("M", "inside/a.txt"),)
    assert "+feature" in client.diff("main", "feature")
    assert client.changes() == ()
    assert client.diff() == ""
    with pytest.raises(GitError):
        client.changes("absent")
    with pytest.raises(GitError):
        client.diff("absent")


def test_a_rename_keeps_its_old_path_and_a_crossing_rename_does_not(repo: Path) -> None:
    git(repo, "mv", "inside/a.txt", "inside/b.txt")
    git(repo, "mv", "outside/x.txt", "inside/x.txt")
    git(repo, "commit", "-m", "moves")
    client = SyncGitClient(repo)

    assert set(client.changes("HEAD~1", "HEAD")) == {
        GitChange("R", "inside/b.txt", "inside/a.txt"),
        GitChange("R", "inside/x.txt", "outside/x.txt"),
    }
    assert set(client.within(PathScope(repo / "inside")).changes("HEAD~1", "HEAD")) == {
        GitChange("R", "inside/b.txt", "inside/a.txt"),
        GitChange("A", "inside/x.txt"),
    }
    assert set(client.within(PathScope(repo / "outside")).changes("HEAD~1", "HEAD")) == {
        GitChange("D", "outside/x.txt"),
    }


def test_diff_does_not_depend_on_the_configuration_of_the_user(repo: Path) -> None:
    git(repo, "config", "diff.noprefix", "true")
    git(repo, "config", "color.ui", "always")
    git(repo, "config", "diff.external", "false")
    write(repo / "inside" / "a.txt", "a2\n")

    diff = SyncGitClient(repo).diff()
    assert "--- a/inside/a.txt" in diff
    assert "\x1b" not in diff


def test_read_files_of_a_commit(repo: Path) -> None:
    (repo / "inside" / "raw.bin").write_bytes(b"\x00\r\n\xff")
    write(repo / "inside" / "with space é.txt", "s\n")
    write(repo / "inside" / "empty.txt", "")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "files")
    write(repo / "inside" / "a.txt", "not committed\n")
    client = SyncGitClient(repo / "inside")

    names = ["raw.bin", "with space é.txt", "empty.txt", "a.txt", "absent.txt"]
    assert client.read_files(names) == {
        "raw.bin": b"\x00\r\n\xff",
        "with space é.txt": "s\n".encode(),
        "empty.txt": b"",
        "a.txt": b"a\n",
    }
    many = [*names, *(f"absent-{number}" for number in range(300))]
    assert client.read_files(many) == client.read_files(names)
    assert client.read_file("raw.bin", "HEAD~1") is None
    assert client.read_files([]) == {}
    with pytest.raises(GitError, match="does not exist: absent"):
        client.read_file("a.txt", "absent")


def test_log_gives_whole_commits(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    git(repo, "commit", "-am", "subject é\n\nbody one\n\nbody two")
    client = SyncGitClient(repo)

    newest, oldest = client.log()
    assert (newest.subject, newest.body) == ("subject é", "body one\n\nbody two")
    assert (newest.author_name, newest.author_email) == ("Tester", "test@example.com")
    assert newest.parents == (oldest.id,)
    assert newest.authored_at.tzinfo is not None
    assert client.log(limit=1) == (newest,)
    assert client.log("outside/x.txt") == (oldest,)
    assert client.last_commit("outside/x.txt") == oldest
    assert client.last_commit("absent.txt") is None
    assert SyncGitClient(repo / "outside").log() == (oldest,)
    with pytest.raises(GitError, match="does not exist"):
        client.log(revision="absent")
    with pytest.raises(GitArgumentError, match="limit"):
        client.log(limit=0)


def test_branches(repo: Path, tmp_path: Path) -> None:
    git(tmp_path, "clone", str(repo), "clone")
    git(tmp_path / "clone", "branch", "feature/one")
    head = git(repo, "rev-parse", "HEAD").strip()

    found = {branch.name: branch for branch in SyncGitClient(tmp_path / "clone").branches()}
    assert set(found) == {"main", "feature/one", "origin/main"}
    assert (found["main"].current, found["main"].upstream) == (True, "origin/main")
    assert (found["feature/one"].current, found["feature/one"].upstream) == (False, None)
    assert found["origin/main"].remote is True
    assert {branch.commit for branch in found.values()} == {head}


@pytest.mark.parametrize("revision", ["--output=/tmp/owned", "-p", "", "HEAD\nx", "a..b"])
def test_a_revision_that_git_could_read_as_an_option_is_refused(repo: Path, revision: str) -> None:
    client = SyncGitClient(repo)
    for call in (
        lambda: client.changes(revision),
        lambda: client.diff("HEAD", revision),
        lambda: client.resolve_commit(revision),
        lambda: client.log(revision=revision),
    ):
        with pytest.raises(GitArgumentError):
            call()


def test_a_path_outside_the_workspace_or_the_scope_is_refused(repo: Path) -> None:
    inside = SyncGitClient(repo / "inside")
    scoped = SyncGitClient(repo).within(PathScope(repo, excluded=(Path("outside"),)))
    for client, path in ((inside, "../outside/x.txt"), (scoped, "outside/x.txt")):
        for call in (client.is_tracked, client.read_file, client.last_commit):
            with pytest.raises(GitScopeError, match="outside the scope"):
                call(path)
        with pytest.raises(GitScopeError):
            client.diff(path=path)
        with pytest.raises(GitScopeError):
            client.ignored([path])
    with pytest.raises(GitScopeError, match="outside the workspace"):
        inside.within(PathScope(repo))


@pytest.mark.parametrize("path", ["*", ":(top)outside", "outsid*", "outside/*"])
def test_a_path_is_never_a_pattern(repo: Path, path: str) -> None:
    write(repo / "outside" / "x.txt", "secret\n")
    git(repo, "commit", "-am", "outside only")
    client = SyncGitClient(repo).within(PathScope(repo, excluded=(Path("outside"),)))
    try:
        assert client.diff("HEAD~1", "HEAD", path=path) == ""
        assert client.last_commit(path) is None
    except GitScopeError:
        pass


def test_an_excluded_folder_is_in_no_read(repo: Path) -> None:
    write(repo / "outside" / "x.txt", "secret\n")
    write(repo / "outside" / "new.txt", "secret\n")
    write(repo / "inside" / "a.txt", "a2\n")
    client = SyncGitClient(repo).within(PathScope(repo, excluded=(Path("outside"),)))

    assert client.tracked_files() == ("inside/a.txt",)
    assert client.untracked_files() == ()
    assert client.status() == (GitStatus("inside/a.txt", " ", "M"),)
    assert client.changes() == (GitChange("M", "inside/a.txt"),)
    assert "secret" not in client.diff()


def test_only_included_paths_are_read(repo: Path) -> None:
    write(repo / "inside" / "b.txt", "b\n")
    git(repo, "add", ".")
    scope = PathScope(repo, included=(Path("inside/b.txt"), Path("outside")))

    assert SyncGitClient(repo).within(scope).tracked_files() == ("inside/b.txt", "outside/x.txt")


def test_the_scope_follows_a_file_system_that_ignores_case(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("stackemic.orbits.paths.ignores_case", lambda _root: True)
    client = SyncGitClient(repo).within(PathScope(repo, excluded=(repo / "OUTSIDE",)))

    assert client.tracked_files() == ("inside/a.txt",)
    with pytest.raises(GitScopeError):
        client.read_file("Outside/x.txt")


@symlinks
def test_a_symlink_is_judged_by_where_it_is(repo: Path) -> None:
    (repo / "outside" / "link.txt").symlink_to(repo / "inside" / "a.txt")
    client = SyncGitClient(repo / "inside")

    assert client.untracked_files() == ()
    with pytest.raises(GitScopeError):
        client.is_tracked(repo / "outside" / "link.txt")


@symlinks
def test_an_absolute_path_through_a_symlinked_workspace_is_inside(
    repo: Path, tmp_path: Path
) -> None:
    (tmp_path / "link").symlink_to(repo, target_is_directory=True)

    client = SyncGitClient(tmp_path / "link")
    assert client.is_tracked(tmp_path / "link" / "inside" / "a.txt")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows names cannot hold a CR")
def test_unusual_file_names_stay_exact(repo: Path) -> None:
    write(repo / "inside" / "a\rb\nc.txt", "one\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "unusual")
    write(repo / "inside" / "a\rb\nc.txt", "two\n")
    client = SyncGitClient(repo)

    assert client.changes() == (GitChange("M", "inside/a\rb\nc.txt"),)
    assert client.read_file("inside/a\rb\nc.txt") == b"one\n"


def test_variables_that_select_another_repository_are_ignored(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "other").mkdir()
    git(tmp_path / "other", "init")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other" / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "other"))

    assert SyncGitClient(repo).root() == repo


def test_git_and_its_hooks_do_not_receive_the_secrets_of_the_application(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    environment = SyncGitClient(repo).run("-c", "alias.show-env=!env", "show-env").stdout

    assert "AWS_SECRET_ACCESS_KEY" not in environment
    assert "GIT_TERMINAL_PROMPT=0" in environment


def test_each_command_failure_is_a_git_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slow = SyncGitClient(repo, commands=SyncCommandClient(repo, timeout=0.2))
    with pytest.raises(GitTimeoutError) as late:
        slow.run("-c", "alias.wait=!sleep 5", "wait")
    assert (late.value.status, late.value.code) == (504, "git_timeout")
    assert isinstance(late.value.__cause__, CommandTimeoutError)
    small = SyncGitClient(repo).with_limits(output_limit=5)
    with pytest.raises(GitOutputLimitError) as large:
        small.run("log")
    assert (large.value.status, large.value.code) == (500, "git_output_limit")
    assert isinstance(large.value.__cause__, CommandOutputLimitError)
    monkeypatch.setenv("PATH", os.devnull)
    with pytest.raises(GitUnavailableError, match="git cannot start") as caught:
        SyncGitClient(repo).status()
    assert (caught.value.status, caught.value.code) == (503, "git_unavailable")
    assert isinstance(caught.value.__cause__, CommandNotFoundError)


def test_with_limits_keeps_the_scope_and_the_worktrees_folder(repo: Path) -> None:
    client = SyncGitClient(repo, worktrees="trees").within(
        PathScope(repo, excluded=(Path("outside"),))
    )

    other = client.with_limits(timeout=7)

    assert (other.scope, other.worktrees_folder) == (client.scope, client.worktrees_folder)
    assert other.run("--version").ok
    asynchronous = GitClient(repo).with_limits(timeout=7)
    assert isinstance(asynchronous, GitClient)


def _installed_locale() -> str | None:
    """An installed UTF-8 locale of one territory, such as ``en_GB.utf8``."""
    try:
        names = subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.split()
    except OSError:
        return None
    return next((name for name in names if "_" in name and name.lower().endswith("utf8")), None)


def _catalog(messages: dict[str, str]) -> bytes:
    """A gettext ``.mo`` file."""
    pairs = sorted({"": "Content-Type: text/plain; charset=UTF-8\n", **messages}.items())
    start = 28 + 16 * len(pairs)
    tables, data = [], b""
    for column in (0, 1):
        for pair in pairs:
            text = pair[column].encode()
            tables.append(struct.pack("<II", len(text), start + len(data)))
            data += text + b"\x00"
    header = struct.pack("<7I", 0x950412DE, 0, len(pairs), 28, 28 + 8 * len(pairs), 0, 0)
    return header + b"".join(tables) + data


def test_a_translated_git_still_tells_that_there_is_no_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locale = _installed_locale()
    if locale is None:
        pytest.skip("no UTF-8 locale of a territory is installed")
    catalog = tmp_path / "locale" / locale.split(".")[0] / "LC_MESSAGES" / "git.mo"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(
        _catalog({"not a git repository (or any of the parent directories): %s": "absent: %s"})
    )
    monkeypatch.setenv("GIT_TEXTDOMAINDIR", str(tmp_path / "locale"))
    monkeypatch.setenv("LANG", locale)
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    (tmp_path / "plain").mkdir()

    assert SyncGitClient(tmp_path / "plain").is_repository() is False


# Comparisons


def _split_branches(repo: Path) -> None:
    """``main`` and ``feature`` each have one commit after they split."""
    git(repo, "checkout", "-b", "feature")
    write(repo / "inside" / "a.txt", "feature\n")
    git(repo, "commit", "-am", "feature")
    git(repo, "checkout", "main")
    write(repo / "outside" / "x.txt", "main\n")
    git(repo, "commit", "-am", "main")


def test_a_direct_comparison_does_not_start_where_the_branches_split(repo: Path) -> None:
    _split_branches(repo)
    client = SyncGitClient(repo)

    assert client.changes("main", "feature") == (GitChange("M", "inside/a.txt"),)
    assert {change.path for change in client.changes("main", "feature", direct=True)} == {
        "inside/a.txt",
        "outside/x.txt",
    }
    assert "outside" not in client.diff("main", "feature")
    assert "outside/x.txt" in client.diff("main", "feature", direct=True)
    assert client.changes("main", "feature", direct=True, path="inside/a.txt") == (
        GitChange("M", "inside/a.txt"),
    )


def test_changes_count_the_lines_of_text_binary_and_renamed_files(repo: Path) -> None:
    write(repo / "inside" / "long.txt", "".join(f"{number}\n" for number in range(20)))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "long")
    git(repo, "mv", "inside/long.txt", "inside/moved.txt")
    with (repo / "inside" / "moved.txt").open("a") as file:
        file.write("more\n")
    (repo / "inside" / "raw.bin").write_bytes(b"\x00\x01")
    write(repo / "inside" / "a.txt", "b\nc\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "changes")
    client = SyncGitClient(repo / "inside")

    assert set(client.changes("HEAD~1", "HEAD", lines=True)) == {
        GitChange("M", "a.txt", added=2, deleted=1),
        GitChange("A", "raw.bin"),
        GitChange("R", "moved.txt", "long.txt", added=1, deleted=0),
    }
    assert GitChange("D", "long.txt") in client.changes("HEAD~1", "HEAD", renames=False)
    assert "rename from" in client.diff("HEAD~1", "HEAD")
    assert "rename from" not in client.diff("HEAD~1", "HEAD", renames=False)


def test_a_diff_has_the_asked_context_and_paths_of_the_workspace(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "1\n2\n3\n")
    git(repo, "commit", "-am", "lines")
    write(repo / "inside" / "a.txt", "1\nchanged\n3\n")
    client = SyncGitClient(repo / "inside")

    diff = client.diff(context=0)

    assert "--- a/a.txt" in diff and "+++ b/a.txt" in diff
    assert "\n 1" not in diff and "+changed" in diff
    assert "\n 1" in client.diff()
    with pytest.raises(GitArgumentError, match="context"):
        client.diff(context=-1)
    patch = client.create_patch()
    git(repo, "checkout", "--", ".")
    assert client.apply_patch(patch).paths == ("a.txt",)


# History ranges


def _commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "--all")
    git(repo, "commit", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def _merged(repo: Path) -> tuple[str, str, str]:
    """A merge of ``feature`` into ``main``: the merge, and the commit of each side."""
    git(repo, "checkout", "-b", "feature")
    write(repo / "inside" / "f.txt", "f\n")
    side = _commit_all(repo, "side")
    git(repo, "checkout", "main")
    write(repo / "outside" / "x.txt", "main\n")
    first = _commit_all(repo, "first")
    git(repo, "merge", "--no-ff", "-m", "merge", "feature")
    return git(repo, "rev-parse", "HEAD").strip(), first, side


def test_log_leaves_out_excluded_and_merge_commits(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    merge, first, side = _merged(repo)
    client = SyncGitClient(repo)

    assert {c.id for c in client.log(exclude=[base])} == {merge, first, side}
    assert {c.id for c in client.log(exclude=[first, "0" * 40], limit=None)} == {merge, side}
    assert {c.id for c in client.log(merges=False, exclude=[base])} == {first, side}
    assert [c.id for c in client.log(first_parent=True, exclude=[base])] == [merge, first]


def test_log_gives_the_changes_of_each_commit(repo: Path) -> None:
    write(repo / "inside" / "a.txt", "a2\n")
    _commit_all(repo, "subject\n\nM")
    _commit_all(repo, "empty")
    write(repo / "inside" / "line\nend.txt", "other\n")
    git(repo, "mv", "outside/x.txt", "outside/y.txt")
    _commit_all(repo, "names")
    client = SyncGitClient(repo)

    names, empty, body, _base = client.log(changes=True)

    assert set(names.changes) == {
        GitChange("A", "inside/line\nend.txt"),
        GitChange("R", "outside/y.txt", "outside/x.txt"),
    }
    assert empty.changes == ()
    assert (body.body, body.changes) == ("M", (GitChange("M", "inside/a.txt"),))
    assert client.log()[0].changes is None


def test_a_merge_has_changes_only_along_the_first_parent(repo: Path) -> None:
    _merged(repo)
    client = SyncGitClient(repo)

    assert client.log(changes=True)[0].changes == ()
    assert client.log(changes=True, first_parent=True)[0].changes == (
        GitChange("A", "inside/f.txt"),
    )


def test_follow_reads_through_a_rename_until_the_file_leaves_the_scope(repo: Path) -> None:
    git(repo, "mv", "outside/x.txt", "inside/x.txt")
    moved_in = _commit_all(repo, "in")
    git(repo, "mv", "inside/x.txt", "inside/y.txt")
    renamed = _commit_all(repo, "renamed")
    whole = SyncGitClient(repo).log("inside/y.txt", follow=True)
    below = SyncGitClient(repo / "inside").log("y.txt", follow=True)

    assert [c.changes for c in whole] == [
        (GitChange("R", "inside/y.txt", "inside/x.txt"),),
        (GitChange("R", "inside/x.txt", "outside/x.txt"),),
        (GitChange("A", "outside/x.txt"),),
    ]
    assert [c.id for c in below] == [renamed, moved_in]
    assert [c.changes for c in below] == [
        (GitChange("R", "y.txt", "x.txt"),),
        (GitChange("A", "x.txt"),),
    ]
    with pytest.raises(GitArgumentError, match="path"):
        SyncGitClient(repo).log(follow=True)


def test_merge_base_and_ancestors(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    _merge, first, side = _merged(repo)
    git(repo, "checkout", "--orphan", "alone")
    _commit_all(repo, "alone")
    client = SyncGitClient(repo)

    assert client.merge_base(first, side) == base
    assert client.merge_base("main", "alone") is None
    assert client.is_ancestor(base, "main") is True
    assert client.is_ancestor("main", base) is False
    with pytest.raises(GitError):
        client.is_ancestor("absent", "main")
    with pytest.raises(GitError):
        client.merge_base("absent", "main")


def test_patches_give_the_text_of_each_commit(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    merge, first, _side = _merged(repo)
    git(repo, "mv", "inside/a.txt", "inside/b.txt")
    rename = _commit_all(repo, "rename")
    client = SyncGitClient(repo / "inside")

    found = client.patches([rename, merge, first, base])

    assert list(found) == [rename, merge, first, base]
    assert "rename from a.txt" in found[rename] and found[rename].startswith("diff --git")
    assert (found[merge], found[first]) == ("", "")
    assert "+a" in found[base] and "outside" not in found[base]
    assert client.patches([]) == {}
    with pytest.raises(GitError, match="Not a commit"):
        client.patches([base, "0" * 40])
    with pytest.raises(GitArgumentError):
        client.patches(["HEAD"])


# Files of a commit, ignore rules, and the index


def test_files_at_lists_the_files_of_a_commit(repo: Path) -> None:
    write(repo / "docs" / "sub" / "é [1].md", "x\n")
    write(repo / "docs" / "a.md", "x\n")
    write(repo / "docs-other.md", "x\n")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},docs/module")
    git(repo, "add", "docs", "docs-other.md")
    git(repo, "commit", "-m", "docs")
    client = SyncGitClient(repo)
    listed = ("docs/a.md", "docs/sub/é [1].md")

    assert client.files_at(folder="docs") == listed
    assert client.files_at("HEAD~1") == ("inside/a.txt", "outside/x.txt")
    assert client.files_at(folder="absent") == ()
    assert SyncGitClient(repo / "docs").files_at() == ("a.md", "sub/é [1].md")
    scoped = client.within(PathScope(repo, excluded=(Path("docs/sub"),)))
    assert scoped.files_at(folder="docs") == ("docs/a.md",)
    assert client.within(PathScope(repo, included=(Path("docs"),))).files_at() == listed
    with pytest.raises(GitScopeError):
        SyncGitClient(repo / "docs").files_at(folder="..")


def test_ignored_can_include_the_tracked_files(repo: Path) -> None:
    write(repo / ".gitignore", "*.txt\n")
    client = SyncGitClient(repo)

    assert client.ignored(["inside/a.txt"]) == frozenset()
    assert client.ignored(["inside/a.txt"], include_tracked=True) == {"inside/a.txt"}


def test_the_index_fingerprint_changes_with_the_staged_files(tmp_path: Path, repo: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init")
    assert SyncGitClient(empty).index_fingerprint()

    client = SyncGitClient(repo / "inside")
    before = client.index_fingerprint()
    write(repo / "inside" / "a.txt", "a2\n")
    assert client.index_fingerprint() == before
    write(repo / "outside" / "x.txt", "x2\n")
    git(repo, "add", "outside")
    assert client.index_fingerprint() == before
    git(repo, "add", "inside")
    assert client.index_fingerprint() != before


@symlinks
def test_files_at_takes_an_absolute_folder_through_a_symlink(repo: Path) -> None:
    link = repo.parent / "deeper" / "link"  # Another depth than the repository.
    link.parent.mkdir()
    link.symlink_to(repo, target_is_directory=True)
    client = SyncGitClient(repo)

    assert client.files_at(folder=link / "inside") == ("inside/a.txt",)
    assert client.files_at(folder=link) == ("inside/a.txt", "outside/x.txt")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses this name")
def test_repository_reads_a_folder_name_with_a_vertical_tab(tmp_path: Path) -> None:
    folder = (tmp_path / "one\x0btwo").resolve()
    folder.mkdir()
    git(folder, "init")

    assert SyncGitClient(folder).repository().root == folder
