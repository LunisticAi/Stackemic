"""Clients that list the files and the folders of one workspace."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator
from pathlib import Path, PurePosixPath

from stackemic.orbits import OrbitClient, PathScope, WorkspaceRoot, threaded
from stackemic.orbits.commands import CommandClient, SyncCommandClient
from stackemic.orbits.git import SyncGitClient

from .errors import FileScopeError, FilesError


class SyncFileClient:
    """Lists the files of one workspace. ``FileClient`` is its async form.

    In a Git repository, a listed file is tracked or untracked, and never one that Git ignores.
    Anywhere else, and in a folder that its repository ignores, each file is listed. Paths are
    relative to the workspace and use ``/``.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        scope: PathScope | None = None,
        commands: SyncCommandClient | None = None,
    ) -> None:
        self.workspace = WorkspaceRoot(Path(workspace))
        self.scope = scope or PathScope(self.workspace.path)
        if not self.workspace.contains(self.scope.root):
            raise FileScopeError("The scope is outside the workspace")
        self._commands = commands or SyncCommandClient(self.workspace.path)

    def within(self, scope: PathScope) -> SyncFileClient:
        """Return a client that lists only the paths of ``scope``."""
        return SyncFileClient(self.workspace.path, scope=scope, commands=self._commands)

    def files(
        self,
        folder: str | Path = ".",
        *,
        include_hidden: bool = False,
        skip: Collection[str] = (),
    ) -> tuple[str, ...]:
        """Return the files in ``folder`` and in the folders below it.

        Args:
            folder: Where to start. The default is the whole workspace.
            include_hidden: Also list names that start with a dot.
            skip: Names of files and folders to leave out, such as ``node_modules``.
        """
        if isinstance(skip, str):
            raise TypeError("skip takes a collection of names, not one string")
        start = self._inside(folder)
        names = frozenset(skip)

        def listed(path: str) -> bool:
            parts = PurePosixPath(path).relative_to(start).parts
            return not names.intersection(parts) and (
                include_hidden or not any(part.startswith(".") for part in parts)
            )

        in_git = self._git_files()
        found = (
            self._walk(start, include_hidden=include_hidden, skip=names)
            if in_git is None
            else in_git
        )
        prefix = "" if start == "." else f"{start}/"
        return tuple(sorted(path for path in found if path.startswith(prefix) and listed(path)))

    def directories(
        self,
        folder: str | Path = ".",
        *,
        include_hidden: bool = False,
        skip: Collection[str] = (),
    ) -> tuple[str, ...]:
        """Return ``folder`` and each folder below it that holds a file at any depth."""
        return tuple(self.file_map(folder, include_hidden=include_hidden, skip=skip))

    def file_map(
        self,
        folder: str | Path = ".",
        *,
        include_hidden: bool = False,
        skip: Collection[str] = (),
    ) -> dict[str, tuple[str, ...]]:
        """Return each folder of ``directories`` with the files that are directly in it."""
        start = self._inside(folder)
        found: dict[str, list[str]] = {start: []}
        for path in self.files(folder, include_hidden=include_hidden, skip=skip):
            parent = PurePosixPath(path).parent
            found.setdefault(str(parent), []).append(path)
            for above in parent.parents:
                if PurePosixPath(start) in (above, *above.parents):
                    found.setdefault(str(above), [])
        return {name: tuple(found[name]) for name in sorted(found)}

    def _inside(self, folder: str | Path) -> str:
        path = self.workspace.resolve(folder)
        if not self.workspace.contains(path) or not self._may_hold_files(path):
            raise FileScopeError(f"The folder is outside the scope: {folder}")
        if not path.is_dir():
            raise FilesError(f"This is not a folder: {folder}", status=404, code="folder_not_found")
        return PurePosixPath(*path.parts[len(self.workspace.path.parts) :]).as_posix()

    def _git_files(self) -> set[str] | None:
        """The files that Git lists, or ``None`` when Git does not manage the workspace."""
        root = self.workspace.path
        # Without this check, a workspace outside Git would need the git program.
        if not any((folder / ".git").exists() for folder in (root, *root.parents)):
            return None
        git = SyncGitClient(root, scope=self.scope, commands=self._commands)
        if not git.is_repository():
            return None
        found = {*git.tracked_files(), *git.untracked_files()}
        if not found and git.ignored(["."]):
            return None
        # Git still lists a tracked file that was deleted from the folder.
        return {path for path in found if os.path.lexists(root / path)}

    def _walk(self, start: str, *, include_hidden: bool, skip: frozenset[str]) -> Iterator[str]:
        root = self.workspace.path

        def fail(error: OSError) -> None:
            path = Path(error.filename)
            name = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
            raise FilesError(f"The folder cannot be read: {name}") from error

        for current, folders, names in os.walk(root / start, onerror=fail):
            folder = Path(current)
            linked = {name for name in folders if (folder / name).is_symlink()}
            folders[:] = [
                name
                for name in folders
                if name != ".git"
                and name not in skip
                and name not in linked
                and (include_hidden or not name.startswith("."))
                and self._may_hold_files(folder / name)
            ]
            # A link to a folder is one entry, as in Git. Its content is not listed.
            for name in (*names, *linked):
                if self.scope.contains(folder / name, follow_symlinks=False):
                    yield (folder / name).relative_to(root).as_posix()

    def _may_hold_files(self, folder: Path) -> bool:
        """Whether the scope has a path in ``folder``."""
        if self.scope.contains(folder, follow_symlinks=False):
            return True
        inside = PathScope(folder)
        return any(inside.contains(path) for path in (self.scope.root, *self.scope.included))


class FileClient(OrbitClient[SyncFileClient]):
    """Lists the files of one workspace.

    ``sync`` is the same client for synchronous code.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        scope: PathScope | None = None,
        commands: CommandClient | None = None,
    ) -> None:
        super().__init__(
            SyncFileClient(workspace, scope=scope, commands=commands.sync if commands else None)
        )

    def within(self, scope: PathScope) -> FileClient:
        """Return a client that lists only the paths of ``scope``."""
        return type(self)._wrapping(self.sync.within(scope))

    files = threaded(SyncFileClient.files)
    directories = threaded(SyncFileClient.directories)
    file_map = threaded(SyncFileClient.file_map)


__all__ = ["FileClient", "SyncFileClient"]
