"""Clients that read and change the Git repository of one workspace."""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from stackemic.orbits import OrbitClient, PathScope, WorkspaceRoot, threaded
from stackemic.orbits.commands import CommandClient, CommandResult, SyncCommandClient

from .arguments import check_branch, check_refspec, check_remote, check_revision
from .attribution import CommitAttribution
from .errors import GitArgumentError, GitError, GitScopeError, NotARepositoryError
from .patches import moved_paths, written_paths
from .runner import GitRunner, git_message, split_lines, split_nul
from .types import (
    GitBranch,
    GitChange,
    GitCommit,
    GitMerge,
    GitPatch,
    GitRemote,
    GitRemoteRef,
    GitRepository,
    GitStatus,
    GitTag,
    GitWorktree,
)

_LOG_FORMAT = "%x00".join(("%H", "%P", "%an", "%ae", "%aI", "%s", "%b"))
_LOG_FIELDS = 7
_REF_FORMAT = "%00".join(
    ("%(refname)", "%(objectname)", "%(upstream:short)", "%(HEAD)", "%(symref)")
)
# The output must not depend on the Git configuration of the user.
_PLAIN_DIFF = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
_TAG_FORMAT = "%00".join(
    (
        "%(refname:strip=2)",
        "%(objecttype)",
        "%(objectname)",
        "%(*objecttype)",
        "%(*objectname)",
        "%(creatordate:iso-strict)",
    )
)
_STATE = re.compile(r"[A-Z]\d*")
_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_PATCH_START = re.compile(r"\x00([0-9a-f]{40}|[0-9a-f]{64})\x00")
_LISTED_PATHS = 200
"""Above this number of paths, the whole tree is listed instead of naming each path."""


class _Place(NamedTuple):
    top: Path
    """The top folder of the repository."""
    prefix: str
    """The workspace in the repository, such as ``packages/api/``, or an empty string."""


class SyncGitClient:
    """Works with the repository of one workspace. ``GitClient`` is its async form.

    Each path that goes in or comes out is relative to the workspace and uses ``/``. A failure
    raises ``GitError``; it never looks like an empty result.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        scope: PathScope | None = None,
        worktrees: str | Path | None = None,
        commands: SyncCommandClient | None = None,
    ) -> None:
        self.workspace = WorkspaceRoot(Path(workspace))
        self.scope = scope or PathScope(self.workspace.path)
        if not self.workspace.contains(self.scope.root):
            raise GitScopeError("The scope is outside the workspace")
        self.worktrees_folder = self.workspace.resolve(worktrees or ".")
        self._git = GitRunner(commands or SyncCommandClient(self.workspace.path))
        self._known_place: _Place | None = None

    def within(self, scope: PathScope) -> SyncGitClient:
        """Return a client that touches only the paths of ``scope``."""
        return self._copy(scope=scope)

    def with_limits(
        self, *, timeout: float | None = None, output_limit: int | None = None
    ) -> SyncGitClient:
        """Return a client with other limits. A limit that is not given stays."""
        return self._copy(
            commands=self._git.commands.with_limits(timeout=timeout, output_limit=output_limit)
        )

    def _copy(
        self, *, scope: PathScope | None = None, commands: SyncCommandClient | None = None
    ) -> SyncGitClient:
        return SyncGitClient(
            self.workspace.path,
            scope=self.scope if scope is None else scope,
            worktrees=self.worktrees_folder,
            commands=self._git.commands if commands is None else commands,
        )

    def run(self, *arguments: str, input: bytes | None = None, check: bool = True) -> CommandResult:
        """Run any Git command. It checks no path, so build the arguments in your code."""
        return self._git.run(*arguments, input=input, check=check)

    # Repository

    def is_repository(self) -> bool:
        """Whether the workspace is in a Git repository."""
        try:
            self._git.run("rev-parse", "--git-dir")
        except NotARepositoryError:
            return False
        return True

    def root(self) -> Path:
        """Return the top folder of the repository."""
        return self._place().top

    def repository(self) -> GitRepository:
        """Return the folders of the repository: this checkout and the main one."""
        output = self._git.run(
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
            "--git-dir",
            "--show-toplevel",
            "--show-superproject-working-tree",
        ).stdout_bytes
        lines = split_lines(os.fsdecode(output))
        if len(lines) not in (3, 4):
            raise GitError("Git did not describe the repository: a path holds a line end")
        common, git_dir, root = map(Path, lines[:3])
        return GitRepository(
            root=root,
            main=self._main_checkout(common, git_dir, root),
            linked=common != git_dir,
            superproject=Path(lines[3]) if len(lines) == 4 else None,
        )

    def _main_checkout(self, common: Path, git_dir: Path, root: Path) -> Path | None:
        if common == git_dir:
            return root
        # A bare repository can also be in a folder that is named ".git".
        bare = self._git.run("config", "--bool", "core.bare", check=False).stdout.strip()
        if common.name == ".git" and bare != "true":
            return common.parent
        recorded = self._git.run("config", "--get", "core.worktree", check=False)
        value = os.fsdecode(recorded.stdout_bytes).rstrip("\r\n")
        return (common / value).resolve() if value else None

    def init(self, branch: str | None = None) -> None:
        """Make the workspace a repository, with ``branch`` as its first branch."""
        options = [] if branch is None else [f"--initial-branch={check_branch(branch)}"]
        self._git.run("init", "--quiet", *options)
        self._known_place = None

    def current_branch(self) -> str | None:
        """Return the checked-out branch, or ``None`` when a commit is checked out instead."""
        return self._git.run("branch", "--show-current").stdout.strip() or None

    def resolve_commit(self, revision: str = "HEAD") -> str | None:
        """Return the full commit id of ``revision``, or ``None`` when it does not exist."""
        result = self._git.run(
            "rev-parse",
            "--verify",
            "--quiet",
            f"{check_revision(revision)}^{{commit}}",
            check=False,
        )
        if result.ok:
            return result.stdout.strip()
        # Raises when the workspace is not in a repository.
        self._place()
        return None

    # Files

    def tracked_files(self) -> tuple[str, ...]:
        """Return the files that are in the index."""
        entries = self._git.lines(
            "ls-files", "-z", "--full-name", "--stage", "--", *self._scope_pathspecs()
        )
        # Each entry is "mode id stage<TAB>path". A submodule is a commit, not a file.
        listed = (entry.partition("\t") for entry in entries)
        return self._file_names(path for info, _, path in listed if not info.startswith("160000"))

    def untracked_files(self) -> tuple[str, ...]:
        """Return the files that are not in the index and that Git does not ignore."""
        return self._listed_files("--others", "--exclude-standard")

    def ignored_files(self) -> tuple[str, ...]:
        """Return the files that Git ignores."""
        return self._listed_files("--others", "--ignored", "--exclude-standard")

    def is_tracked(self, path: str | Path) -> bool:
        """Whether ``path`` is a tracked file, or a folder that holds one."""
        return bool(self._git.lines("ls-files", "-z", "--", self._pathspec(path)))

    def ignored(
        self, paths: Iterable[str | Path], *, include_tracked: bool = False
    ) -> frozenset[str]:
        """Return the ones of ``paths`` that Git ignores. A path does not have to exist.

        A tracked file is left out, also when a rule matches it, unless ``include_tracked``.
        """
        names = [self._inside(path) for path in paths]
        if not names:
            return frozenset()
        # check-ignore has no literal mode: "./" keeps a name such as ":(top)x" a plain path.
        # Exit code 1 says that no path is ignored.
        options = ["--no-index"] if include_tracked else []
        result = self._git.nul(
            ("check-ignore", *options, "-z", "--stdin"), [f"./{name}" for name in names]
        )
        if result.exit_code not in (0, 1):
            self._place()
            raise GitError(git_message(result))
        return frozenset(path.removeprefix("./") for path in split_nul(result.stdout_bytes))

    def read_file(self, path: str | Path, revision: str = "HEAD") -> bytes | None:
        """Return the content of a file in a commit, or ``None`` when it has no such file."""
        return self.read_files([path], revision).get(self._inside(path))

    def files_at(self, revision: str = "HEAD", folder: str | Path = ".") -> tuple[str, ...]:
        """Return the files that a commit holds in ``folder``.

        ``read_files(files_at(revision, "docs"), revision)`` gives their content.
        """
        commit = self._existing_commit(revision)
        absolute = self._absolute(folder)
        if not self._holds(absolute):
            raise GitScopeError(f"The folder is outside the workspace: {folder}")
        name = (self._place().prefix + self._below_workspace(absolute)).rstrip("/")
        entries = self._git.lines(
            "ls-tree", "-r", "-z", "--full-tree", commit, "--", *([name] if name else [])
        )
        found = []
        for entry in entries:
            details, _, path = entry.partition("\t")
            if details.split()[1] == "blob":
                relative = self._relative(path)
                if self.scope.contains(self.workspace.path / relative, follow_symlinks=False):
                    found.append(relative)
        return tuple(sorted(found))

    def index_fingerprint(self) -> str:
        """Return an identity of the staged files of the scope.

        It changes when a staged file changes, and not when only the folder does.
        """
        listed = self._git.run(
            "ls-files", "-z", "--stage", "--full-name", "--", *self._scope_pathspecs()
        )
        return hashlib.sha256(listed.stdout_bytes).hexdigest()

    def read_files(self, paths: Iterable[str | Path], revision: str = "HEAD") -> dict[str, bytes]:
        """Return the content of each file that the commit holds. Absent files are left out."""
        commit = self._existing_commit(revision)
        prefix = self._place().prefix
        wanted = {prefix + name: name for name in map(self._inside, paths)}
        if not wanted:
            return {}
        named = list(wanted) if len(wanted) <= _LISTED_PATHS else []
        blobs: dict[str, str] = {}
        for entry in self._git.lines("ls-tree", "-r", "-z", "--full-tree", commit, "--", *named):
            details, _, name = entry.partition("\t")
            _mode, kind, blob = details.split()
            if kind == "blob" and name in wanted:
                blobs[wanted[name]] = blob
        return self._read_blobs(blobs)

    # Differences

    def status(self) -> tuple[GitStatus, ...]:
        """Return each path that differs from the last commit, with the untracked files."""
        fields = iter(
            self._git.lines(
                "--no-optional-locks",
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
                "--",
                *self._scope_pathspecs(),
            )
        )
        entries = []
        for field in fields:
            index, worktree, path = field[0], field[1], field[3:]
            moved = "R" in field[:2] or "C" in field[:2]
            previous = self._relative(next(fields)) if moved else None
            entries.append(GitStatus(self._relative(path), index, worktree, previous))
        return tuple(entries)

    def changes(
        self,
        base: str = "HEAD",
        compare: str | None = None,
        *,
        path: str | Path | None = None,
        direct: bool = False,
        renames: bool = True,
        lines: bool = False,
    ) -> tuple[GitChange, ...]:
        """Return the changed files between ``base`` and the folder, or ``base`` and ``compare``.

        With ``compare``, the comparison starts at the commit where the two histories split,
        unless ``direct`` compares the two revisions. A file that moves into the scope is an
        added file, and one that moves out is a deleted one. ``lines`` also counts the added
        and the deleted lines.
        """
        arguments = (
            "--find-renames" if renames else "--no-renames",
            "-z",
            *_revisions(base, compare, direct),
            "--",
            *(self._scope_pathspecs() if path is None else (self._pathspec(path),)),
        )
        fields = iter(self._git.lines("diff", "--name-status", *arguments))
        changes = []
        for status in fields:
            name = self._relative(next(fields))
            if status[0] in "RC":
                changes.append(GitChange(status[0], self._relative(next(fields)), name))
            else:
                changes.append(GitChange(status[0], name))
        if lines:
            counts = self._line_counts(arguments)
            changes = [
                replace(change, added=counts[change.path][0], deleted=counts[change.path][1])
                for change in changes
            ]
        return tuple(changes)

    def _line_counts(self, arguments: Sequence[str]) -> dict[str, tuple[int | None, int | None]]:
        fields = iter(self._git.lines("diff", "--numstat", *arguments))
        counts = {}
        for field in fields:
            added, deleted, name = field.split("\t", 2)
            if not name:
                # A rename gives the old and the new path in the next two fields.
                next(fields)
                name = next(fields)
            counts[self._relative(name)] = (
                None if added == "-" else int(added),
                None if deleted == "-" else int(deleted),
            )
        return counts

    def diff(
        self,
        base: str = "HEAD",
        compare: str | None = None,
        *,
        path: str | Path | None = None,
        direct: bool = False,
        renames: bool = True,
        context: int = 3,
    ) -> str:
        """Return the text of the same comparison as ``changes``, or of one ``path`` of it.

        ``context`` is the number of unchanged lines around each change.
        """
        pathspecs = self._scope_pathspecs() if path is None else (self._pathspec(path),)
        return self._git.run(
            "diff",
            *_PLAIN_DIFF,
            "--relative",
            _unified(context),
            "--find-renames" if renames else "--no-renames",
            *_revisions(base, compare, direct),
            "--",
            *pathspecs,
        ).stdout

    # History

    def log(
        self,
        path: str | Path | None = None,
        *,
        revision: str = "HEAD",
        limit: int | None = 50,
        exclude: Sequence[str] = (),
        first_parent: bool = False,
        merges: bool = True,
        changes: bool = False,
        follow: bool = False,
    ) -> tuple[GitCommit, ...]:
        """Return the newest commits first. With ``path``, only the commits that change it.

        Args:
            path: A file or a folder.
            revision: The commit where the history starts.
            limit: The largest number of commits. ``None`` gives each commit.
            exclude: Leave out the history of these revisions. A commit that the repository no
                longer has excludes nothing.
            first_parent: Follow only the first parent of each merge.
            merges: Also give the merge commits.
            changes: Also give the changed files. A merge has none, except with
                ``first_parent``, where it has the ones that it brought.
            follow: Read the file ``path`` through its renames, with its changes. The history
                ends before the first commit in which the file is outside the scope.
        """
        if limit is not None and limit < 1:
            raise GitArgumentError("The limit must be 1 or more")
        if follow and path is None:
            raise GitArgumentError("follow needs a path")
        if isinstance(exclude, str):
            raise TypeError("exclude is a list of revisions, not one string")
        excluded = [check_revision(item) for item in exclude]
        commit = self.resolve_commit(revision)
        if commit is None:
            if revision == "HEAD":
                return ()
            raise GitError(f"The revision does not exist: {revision}")
        if follow:
            assert path is not None
            # Git refuses a case-insensitive path with --follow.
            pathspecs: tuple[str, ...] = (
                f":(top,literal){self._place().prefix}{self._inside(path)}",
            )
        elif path is not None:
            pathspecs = (self._pathspec(path),)
        else:
            pathspecs = () if self._covers_repository() else self._scope_pathspecs()
        options = [] if limit is None else [f"--max-count={limit}"]
        if first_parent:
            options.append("--first-parent")
        if not merges:
            options.append("--no-merges")
        if follow:
            options.append("--follow")
        if changes or follow:
            options.append(f"--diff-merges={'first-parent' if first_parent else 'off'}")
        if excluded:
            options += ["--ignore-missing", commit, "--not", *excluded]
        else:
            options.append(commit)
        found = self._read_commits(*options, "--", *pathspecs, changes=changes or follow)
        return self._until_outside_scope(found) if follow else found

    def _until_outside_scope(self, commits: Sequence[GitCommit]) -> tuple[GitCommit, ...]:
        """The history of a followed file, up to where it came into the scope."""

        def inside(name: str) -> bool:
            return self.scope.contains(self.workspace.path / name, follow_symlinks=False)

        kept = []
        for commit in commits:
            changes = commit.changes or ()
            if not all(inside(change.path) for change in changes):
                break
            crossed = any(
                change.previous_path is not None and not inside(change.previous_path)
                for change in changes
            )
            if crossed:
                added = tuple(GitChange("A", change.path) for change in changes)
                kept.append(replace(commit, changes=added))
                break
            kept.append(commit)
        return tuple(kept)

    def merge_base(self, first: str, second: str) -> str | None:
        """Return the commit where two histories split, or ``None`` when they share none."""
        result = self._answer("merge-base", check_revision(first), check_revision(second))
        return result.stdout.strip() if result.ok else None

    def is_ancestor(self, commit: str, of: str) -> bool:
        """Whether the history of ``of`` holds ``commit``."""
        return self._answer(
            "merge-base", "--is-ancestor", check_revision(commit), check_revision(of)
        ).ok

    def _answer(self, *arguments: str) -> CommandResult:
        """Run a command whose exit code 1 is an answer, not a failure."""
        result = self._git.run(*arguments, check=False)
        if result.exit_code not in (0, 1):
            self._place()
            raise GitError(git_message(result))
        return result

    def patches(self, commits: Iterable[str], *, context: int = 3) -> dict[str, str]:
        """Return the text of each commit against its first parent, in the given order.

        Each commit is a full id. A merge, or a commit that changes nothing in the scope, has
        an empty text.
        """
        unified = _unified(context)
        ids = list(dict.fromkeys(commits))
        wrong = [item for item in ids if not _COMMIT_ID.fullmatch(item)]
        if wrong:
            raise GitArgumentError(f"The commit id is not valid: {wrong[0]!r}")
        if not ids:
            return {}
        data = "".join(f"{item}\n" for item in ids).encode()
        # diff-tree says nothing about an id that it does not know.
        kinds = self._git.run("cat-file", "--batch-check=%(objecttype)", input=data)
        for item, kind in zip(ids, split_lines(kinds.stdout), strict=True):
            if kind != "commit":
                raise GitError(f"Not a commit of this repository: {item}")
        output = self._git.run(
            "diff-tree",
            "--stdin",
            "--root",
            "-r",
            "-p",
            "--find-renames",
            "--relative",
            unified,
            *_PLAIN_DIFF,
            "--format=%x00%H%x00",
            "--",
            *self._scope_pathspecs(),
            input=data,
        ).stdout
        texts = dict.fromkeys(ids, "")
        found = [match for match in _PATCH_START.finditer(output) if match[1] in texts]
        for match, following in zip(found, [*found[1:], None], strict=True):
            end = following.start() if following else len(output)
            texts[match[1]] = output[match.end() : end].lstrip("\n")
        return texts

    def last_commit(self, path: str | Path | None = None) -> GitCommit | None:
        """Return the newest commit, or the newest one that changes ``path``."""
        return next(iter(self.log(path, limit=1)), None)

    # Branches

    def branches(self) -> tuple[GitBranch, ...]:
        """Return the local branches, then the remote branches that the repository knows."""
        output = self._git.run(
            "for-each-ref", f"--format={_REF_FORMAT}", "refs/heads", "refs/remotes"
        ).stdout
        branches = []
        for line in split_lines(output):
            ref, commit, upstream, head, symbolic = line.split("\x00")
            if symbolic:
                continue
            _refs, kind, name = ref.split("/", 2)
            branches.append(
                GitBranch(name, commit, kind == "remotes", head == "*", upstream or None)
            )
        return tuple(branches)

    def create_branch(self, name: str, *, start: str = "HEAD") -> GitBranch:
        """Create a branch at ``start``. The checked-out branch stays."""
        self._git.run("branch", check_branch(name), check_revision(start))
        return next(item for item in self.branches() if not item.remote and item.name == name)

    def delete_branch(self, name: str, *, force: bool = False) -> None:
        """Delete a branch. Without ``force``, Git refuses one that is not merged."""
        self._git.run("branch", "-D" if force else "-d", check_branch(name))

    def checkout(self, name: str, *, detach: bool = False) -> None:
        """Check out a branch, or with ``detach`` the commit of any revision.

        Git refuses when it would overwrite a local change.
        """
        # The last "--" makes Git read the name as a revision, never as a file to restore.
        if detach:
            self._git.run("checkout", "--detach", check_revision(name), "--")
        else:
            self._git.run("checkout", check_branch(name), "--")

    def merge(self, branch: str) -> GitMerge:
        """Merge a branch into the checked-out one. Conflicts are a result, not an error."""
        result = self._git.run("merge", "--no-edit", check_branch(branch), check=False)
        if result.ok:
            return GitMerge(merged=True)
        self._place()
        conflicts = self._conflicts()
        if not conflicts:
            raise GitError(git_message(result))
        return GitMerge(merged=False, conflicts=conflicts)

    def _conflicts(self) -> tuple[str, ...]:
        """The paths that the index holds unmerged."""
        unmerged = self._git.lines("diff", "--name-only", "--diff-filter=U", "-z")
        return tuple(self._relative(path) for path in dict.fromkeys(unmerged))

    def abort_merge(self) -> None:
        """Go back to the state before a merge that stopped on conflicts."""
        self._git.run("merge", "--abort")

    # Remotes and tags

    def remotes(self) -> tuple[GitRemote, ...]:
        """Return the remotes of the repository.

        An address can hold a password. Do not show it to a caller.
        """
        return tuple(
            GitRemote(name, self._remote_url(name), self._remote_url(name, "--push"))
            for name in split_lines(self._git.run("remote").stdout)
        )

    def _remote_url(self, name: str, *options: str) -> str:
        output = self._git.run("remote", "get-url", *options, "--", name).stdout
        return output.removesuffix("\n")

    def remote_refs(
        self, remote: str = "origin", names: Sequence[str] = ()
    ) -> tuple[GitRemoteRef, ...]:
        """Ask the remote for its refs, or for the ones that ``names`` match."""
        patterns = [
            pattern for name in map(check_refspec, names) for pattern in (name, f"{name}^{{}}")
        ]
        output = self._git.run("ls-remote", "--", check_remote(remote), *patterns).stdout
        refs: dict[str, str] = {}
        for line in split_lines(output):
            commit, _, name = line.partition("\t")
            # The line of the commit of an annotated tag follows the one of the tag.
            refs[name.removesuffix("^{}")] = commit
        return tuple(GitRemoteRef(name, commit) for name, commit in refs.items())

    def fetch(
        self, remote: str = "origin", refs: Sequence[str] = (), *, depth: int | None = None
    ) -> None:
        """Get commits from a remote name or an address.

        ``resolve_commit("FETCH_HEAD")`` gives the commit that was fetched.
        """
        if isinstance(refs, str):
            raise TypeError("refs is a list of refs, not one string")
        if depth is not None and depth < 1:
            raise GitArgumentError("The depth must be 1 or more")
        options = [] if depth is None else [f"--depth={depth}"]
        names = [check_refspec(ref) for ref in refs]
        self._git.run("fetch", "--quiet", *options, "--", check_remote(remote), *names)

    def push(
        self, branch: str | None = None, remote: str = "origin", *, set_upstream: bool = False
    ) -> None:
        """Send a branch, by default the checked-out one, to the same name on the remote."""
        if branch is None:
            branch = self.current_branch()
            if branch is None:
                raise GitArgumentError("No branch is checked out")
        ref = f"refs/heads/{check_branch(branch)}"
        options = ["--set-upstream"] if set_upstream else []
        self._git.run("push", "--quiet", *options, "--", check_remote(remote), f"{ref}:{ref}")

    def tags(self) -> tuple[GitTag, ...]:
        """Return the tags."""
        output = self._git.run("for-each-ref", f"--format={_TAG_FORMAT}", "refs/tags").stdout
        tags = []
        for line in split_lines(output):
            name, kind, target, peeled_kind, peeled, date = line.split("\x00")
            annotated = kind == "tag"
            if annotated:
                kind, target = peeled_kind, peeled
            tags.append(
                GitTag(
                    name,
                    target if kind == "commit" else None,
                    datetime.fromisoformat(date) if date else None,
                    annotated,
                )
            )
        return tuple(tags)

    # Worktrees

    def worktrees(self) -> tuple[GitWorktree, ...]:
        """Return the worktrees of the repository. The main one is first."""
        found: list[GitWorktree] = []
        details: dict[str, str] = {}
        for field in self._git.lines("worktree", "list", "--porcelain", "-z"):
            if field:
                name, _, value = field.partition(" ")
                details[name] = value
                continue
            commit = details.get("HEAD")
            found.append(
                GitWorktree(
                    path=Path(details["worktree"]),
                    commit=commit if commit and commit.strip("0") else None,
                    branch=details.get("branch", "").removeprefix("refs/heads/") or None,
                    locked="locked" in details,
                    prunable="prunable" in details,
                    main=not found and "bare" not in details,
                    bare="bare" in details,
                )
            )
            details = {}
        # For a submodule, Git lists its own folder instead of the checkout.
        if found[0].main and not (found[0].path / ".git").exists():
            main = self.repository().main
            if main is not None:
                found[0] = replace(found[0], path=main)
        return tuple(found)

    def create_worktree(
        self, branch: str, path: str | Path, *, start: str = "HEAD", anywhere: bool = False
    ) -> GitWorktree:
        """Check out ``branch`` in a new folder. A branch that does not exist starts at ``start``.

        ``path`` starts at the worktrees folder of the client and must stay in it. The folder
        must be absent or empty. Pass ``anywhere=True`` only for a path that your code chose.
        """
        check_branch(branch)
        folder = self._worktree_folder(path, anywhere)
        if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
            raise GitError(f"The worktree folder is not empty: {path}")
        new_branch = self.resolve_commit(f"refs/heads/{branch}") is None
        if new_branch:
            self._existing_commit(start)
            self._git.run("worktree", "add", "-b", branch, str(folder), start)
        else:
            self._git.run("worktree", "add", str(folder), branch)
        created = next(item for item in self.worktrees() if item.path.resolve() == folder)
        return replace(created, new_branch=new_branch)

    def remove_worktree(
        self, path: str | Path, *, force: bool = False, anywhere: bool = False
    ) -> None:
        """Remove a worktree and its folder. The branch stays.

        Without ``force``, Git refuses when the folder holds changes. A locked worktree is
        always refused. Pass ``anywhere=True`` only for a path that your code chose.
        """
        folder = str(self._worktree_folder(path, anywhere))
        self._git.run("worktree", "remove", *(["--force"] if force else []), folder)

    def prune_worktrees(self) -> None:
        """Forget the worktrees whose folder is gone."""
        self._git.run("worktree", "prune")

    # Commits and patches

    def commit(
        self,
        message: str,
        *,
        paths: Sequence[str | Path] = (),
        all_changes: bool = False,
        allow_empty: bool = False,
        attribution: CommitAttribution | None = None,
    ) -> GitCommit:
        """Commit the index, after ``paths`` or all changes of the scope are added to it.

        Raises ``GitScopeError`` when the index already holds a path outside the scope. The
        index is then not changed.
        """
        if not message.strip():
            raise GitArgumentError("The commit message is empty")
        if paths and all_changes:
            raise GitArgumentError("Give paths or all_changes, not both")
        pathspecs = [self._pathspec(path) for path in paths]
        if all_changes:
            pathspecs = list(self._scope_pathspecs())
        self._check_index()
        if pathspecs:
            self._git.run("add", "--all", "--", *pathspecs)
        text = attribution.apply(message) if attribution else message
        self._git.run(
            "commit",
            "--file=-",
            *(["--allow-empty"] if allow_empty else []),
            input=text.encode("utf-8", errors="surrogateescape"),
        )
        # Not `last_commit`: a commit of a merge can change no path of a narrow scope.
        return self._read_commits("--max-count=1", self._existing_commit("HEAD"))[0]

    def create_patch(
        self, paths: Sequence[str | Path] = (), *, staged: bool = True, unstaged: bool = True
    ) -> bytes:
        """Return the changes since the last commit as a patch, with binary files.

        It is empty when nothing changed. Untracked files are not in it.
        """
        if not staged and not unstaged:
            raise GitArgumentError("A patch needs the staged or the unstaged changes")
        source = {(True, True): ["HEAD"], (True, False): ["--cached"], (False, True): []}
        pathspecs = [self._pathspec(path) for path in paths] or self._scope_pathspecs()
        return self._git.run(
            "diff", *_PLAIN_DIFF, "--binary", *source[staged, unstaged], "--", *pathspecs
        ).stdout_bytes

    def apply_patch(self, patch: bytes, *, three_way: bool = False) -> GitPatch:
        """Apply a patch to the folder and return the paths that it names.

        The patch is refused before any change when it reads or writes a path outside the scope.
        With ``three_way``, a patch that does not fit exactly is merged, and conflicts are a
        result. A three-way patch is also added to the index.
        """
        top, _prefix = self._place()
        apply = ("-C", str(top), "apply")
        listed = self._git.run(*apply, "--numstat", "-z", "-", input=patch).stdout_bytes
        numbers = listed.decode("utf-8", errors="surrogateescape")
        paths = dict.fromkeys([*written_paths(numbers), *moved_paths(patch)])
        self._refuse_outside(paths)
        named = tuple(self._relative(path) for path in paths)
        if not three_way:
            self._git.run(*apply, "-", input=patch)
            return GitPatch(named)
        if self._conflicts():
            raise GitError("The index has conflicts that are not resolved")
        result = self._git.run(*apply, "--3way", "-", input=patch, check=False)
        if result.ok:
            return GitPatch(named)
        conflicts = self._conflicts()
        if not conflicts:
            raise GitError(git_message(result))
        return GitPatch(named, conflicts)

    # Paths

    def _place(self) -> _Place:
        if self._known_place is None:
            prefix = self._git.run("rev-parse", "--show-prefix").stdout_bytes
            text = os.fsdecode(prefix).rstrip("\r\n")
            depth = len(text.strip("/").split("/")) if text else 0
            folder = self.workspace.path
            self._known_place = _Place(folder.parents[depth - 1] if depth else folder, text)
        return self._known_place

    def _relative(self, path: str) -> str:
        """Turn a path of the repository into a path of the workspace."""
        prefix = self._place().prefix
        return posixpath.relpath(path, prefix) if prefix else path

    def _below_workspace(self, path: Path) -> str:
        return "/".join(path.parts[len(self.workspace.path.parts) :])

    def _absolute(self, path: str | Path) -> Path:
        """The path of the workspace that ``path`` names, with its last part not followed."""
        given = Path(path)
        if given.is_absolute():
            located = given.parent.resolve() / given.name
            # Outside the workspace, a link can be another name of the workspace itself.
            if given.resolve() == self.workspace.path and not self._holds(located):
                return self.workspace.path
            given = located
        return Path(os.path.normpath(self.workspace.path / given))

    def _holds(self, path: Path) -> bool:
        """Whether the workspace holds ``path``, with a symlink judged by where it is."""
        return PathScope(self.workspace.path).contains(path, follow_symlinks=False)

    def _inside(self, path: str | Path) -> str:
        """Check a path of the caller and return it relative to the workspace.

        A symlink is judged by where it is, because Git stores the link and not its target.
        """
        absolute = self._absolute(path)
        if not self.scope.contains(absolute, follow_symlinks=False):
            raise GitScopeError(f"The path is outside the scope: {path}")
        return self._below_workspace(absolute)

    def _magic(self, *words: str) -> str:
        return ",".join((*words, "top", "literal", *(["icase"] if self.scope.ignores_case else [])))

    def _pathspec(self, path: str | Path) -> str:
        return f":({self._magic()}){self._place().prefix}{self._inside(path)}"

    def _scope_pathspecs(self) -> tuple[str, ...]:
        prefix = self._place().prefix
        roots = self.scope.included or (self.scope.root,)
        included = (f":({self._magic()}){prefix}{self._below_workspace(root)}" for root in roots)
        excluded = (
            f":({self._magic('exclude')}){prefix}{self._below_workspace(root)}"
            for root in self.scope.excluded
            if self.workspace.contains(root)
        )
        return (*included, *excluded)

    def _covers_repository(self) -> bool:
        scope = self.scope
        return scope.root == self._place().top and not scope.included and not scope.excluded

    def _refuse_outside(self, paths: Iterable[str]) -> None:
        top = self._place().top
        outside = [
            path for path in paths if not self.scope.contains(top / path, follow_symlinks=False)
        ]
        if outside:
            raise GitScopeError("These paths are outside the scope: " + ", ".join(outside))

    def _check_index(self) -> None:
        self._refuse_outside(
            self._git.lines("diff", "--cached", "--name-only", "--no-renames", "-z")
        )

    def _worktree_folder(self, path: str | Path, anywhere: bool) -> Path:
        root = WorkspaceRoot(self.worktrees_folder)
        folder = root.resolve(path)
        if not anywhere and (folder == root.path or not root.contains(folder)):
            raise GitScopeError(f"The worktree is outside the worktrees folder: {path}")
        return folder

    # Reads

    def _listed_files(self, *options: str) -> tuple[str, ...]:
        listed = self._git.lines(
            "ls-files", "-z", "--full-name", *options, "--", *self._scope_pathspecs()
        )
        # An entry that ends with "/" is another repository in a folder, not a file.
        return self._file_names(path for path in listed if not path.endswith("/"))

    def _file_names(self, paths: Iterable[str]) -> tuple[str, ...]:
        return tuple(sorted({self._relative(path) for path in paths}))

    def _read_commits(self, *arguments: str, changes: bool = False) -> tuple[GitCommit, ...]:
        listing = ("--name-status", "--find-renames") if changes else ()
        fields = self._git.lines(
            "log",
            "-z",
            "--no-show-signature",
            "--no-color",
            "--encoding=UTF-8",
            f"--format={_LOG_FORMAT}",
            *listing,
            *arguments,
        )
        commits = []
        index = 0
        while index < len(fields):
            commit = _commit(fields[index : index + _LOG_FIELDS])
            index += _LOG_FIELDS
            if changes:
                found = []
                # A state is one letter and digits; a commit id is 40 or 64 characters.
                while index < len(fields) and _STATE.fullmatch(fields[index].removeprefix("\n")):
                    state = fields[index].removeprefix("\n")[0]
                    count = 2 if state in "RC" else 1
                    names = [self._relative(name) for name in fields[index + 1 : index + 1 + count]]
                    previous = names[0] if count == 2 else None
                    found.append(GitChange(state, names[-1], previous))
                    index += 1 + count
                commit = replace(commit, changes=tuple(found))
            commits.append(commit)
        return tuple(commits)

    def _existing_commit(self, revision: str) -> str:
        commit = self.resolve_commit(revision)
        if commit is None:
            raise GitError(f"The revision does not exist: {revision}")
        return commit

    def _read_blobs(self, blobs: dict[str, str]) -> dict[str, bytes]:
        if not blobs:
            return {}
        request = "".join(f"{blob}\n" for blob in blobs.values()).encode()
        output = self._git.run("cat-file", "--batch", input=request).stdout_bytes
        contents: dict[str, bytes] = {}
        position = 0
        for name in blobs:
            end = output.index(b"\n", position)
            size = int(output[position:end].split()[2])
            contents[name] = output[end + 1 : end + 1 + size]
            position = end + size + 2
        return contents


def _revisions(base: str, compare: str | None, direct: bool) -> tuple[str, ...]:
    if compare is None:
        return (check_revision(base),)
    if direct:
        return (check_revision(base), check_revision(compare))
    return (f"{check_revision(base)}...{check_revision(compare)}",)


def _unified(context: int) -> str:
    if context < 0:
        raise GitArgumentError("The context must be 0 or more")
    return f"--unified={context}"


def _commit(fields: Sequence[str]) -> GitCommit:
    commit, parents, name, email, authored_at, subject, body = fields
    return GitCommit(
        id=commit,
        parents=tuple(parents.split()),
        author_name=name,
        author_email=email,
        authored_at=datetime.fromisoformat(authored_at),
        subject=subject,
        body=body.rstrip("\n"),
    )


class GitClient(OrbitClient[SyncGitClient]):
    """Works with the repository of one workspace.

    ``sync`` is the same client for synchronous code.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        scope: PathScope | None = None,
        worktrees: str | Path | None = None,
        commands: CommandClient | None = None,
    ) -> None:
        super().__init__(
            SyncGitClient(
                workspace,
                scope=scope,
                worktrees=worktrees,
                commands=commands.sync if commands else None,
            )
        )

    def within(self, scope: PathScope) -> GitClient:
        """Return a client that touches only the paths of ``scope``."""
        return type(self)._wrapping(self.sync.within(scope))

    def with_limits(
        self, *, timeout: float | None = None, output_limit: int | None = None
    ) -> GitClient:
        """Return a client with other limits. A limit that is not given stays."""
        return type(self)._wrapping(
            self.sync.with_limits(timeout=timeout, output_limit=output_limit)
        )

    run = threaded(SyncGitClient.run)
    repository = threaded(SyncGitClient.repository)
    init = threaded(SyncGitClient.init)
    remotes = threaded(SyncGitClient.remotes)
    remote_refs = threaded(SyncGitClient.remote_refs)
    fetch = threaded(SyncGitClient.fetch)
    push = threaded(SyncGitClient.push)
    tags = threaded(SyncGitClient.tags)
    is_repository = threaded(SyncGitClient.is_repository)
    root = threaded(SyncGitClient.root)
    current_branch = threaded(SyncGitClient.current_branch)
    resolve_commit = threaded(SyncGitClient.resolve_commit)
    tracked_files = threaded(SyncGitClient.tracked_files)
    untracked_files = threaded(SyncGitClient.untracked_files)
    ignored_files = threaded(SyncGitClient.ignored_files)
    is_tracked = threaded(SyncGitClient.is_tracked)
    ignored = threaded(SyncGitClient.ignored)
    read_file = threaded(SyncGitClient.read_file)
    read_files = threaded(SyncGitClient.read_files)
    files_at = threaded(SyncGitClient.files_at)
    index_fingerprint = threaded(SyncGitClient.index_fingerprint)
    status = threaded(SyncGitClient.status)
    changes = threaded(SyncGitClient.changes)
    merge_base = threaded(SyncGitClient.merge_base)
    is_ancestor = threaded(SyncGitClient.is_ancestor)
    patches = threaded(SyncGitClient.patches)
    diff = threaded(SyncGitClient.diff)
    log = threaded(SyncGitClient.log)
    last_commit = threaded(SyncGitClient.last_commit)
    branches = threaded(SyncGitClient.branches)
    create_branch = threaded(SyncGitClient.create_branch)
    delete_branch = threaded(SyncGitClient.delete_branch)
    checkout = threaded(SyncGitClient.checkout)
    merge = threaded(SyncGitClient.merge)
    abort_merge = threaded(SyncGitClient.abort_merge)
    worktrees = threaded(SyncGitClient.worktrees)
    create_worktree = threaded(SyncGitClient.create_worktree)
    remove_worktree = threaded(SyncGitClient.remove_worktree)
    prune_worktrees = threaded(SyncGitClient.prune_worktrees)
    commit = threaded(SyncGitClient.commit)
    create_patch = threaded(SyncGitClient.create_patch)
    apply_patch = threaded(SyncGitClient.apply_patch)


__all__ = ["GitClient", "SyncGitClient"]
