"""Endpoints that the Git Orbit can publish. Reads and writes are two separate stacks."""

from __future__ import annotations

from typing import Any

from stackemic import DELETE, GET, POST, BaseModel, Stack

from .types import GitBranch, GitChange, GitCommit, GitMerge, GitStatus


class GitReads(Stack(BaseModel)):  # type: ignore[misc]  # Stack() builds the base class
    """Read the Git repository of the workspace."""

    __route__ = "git"

    @GET("branch")
    async def current_branch(self) -> str | None:
        """Return the checked-out branch, or null when a commit is checked out."""
        branch: str | None = await self.ctx.orbits.git.current_branch()
        return branch

    @GET("status")
    async def status(self) -> list[GitStatus]:
        """List the files that differ from the last commit."""
        return list(await self.ctx.orbits.git.status())

    @GET("changes")
    async def changes(self, base: str = "HEAD", compare: str | None = None) -> list[GitChange]:
        """List the changed files between two revisions, or a revision and the folder."""
        return list(await self.ctx.orbits.git.changes(base, compare))

    @GET("diff")
    async def diff(
        self, base: str = "HEAD", compare: str | None = None, path: str | None = None
    ) -> str:
        """Return the text of the changes, of all files or of one path."""
        text: str = await self.ctx.orbits.git.diff(base, compare, path=path)
        return text

    @GET("log")
    async def log(
        self, path: str | None = None, revision: str = "HEAD", limit: int = 50
    ) -> list[GitCommit]:
        """List the newest commits, of the repository or of one path."""
        return list(await self.ctx.orbits.git.log(path, revision=revision, limit=limit))

    @GET("branches")
    async def branches(self) -> list[GitBranch]:
        """List the local and the remote branches."""
        return list(await self.ctx.orbits.git.branches())

    @GET("worktrees")
    async def worktrees(self) -> list[dict[str, Any]]:
        """List the worktrees of the repository."""
        return [_worktree(item) for item in await self.ctx.orbits.git.worktrees()]


class GitWrites(Stack(BaseModel)):  # type: ignore[misc]  # Stack() builds the base class
    """Change the Git repository of the workspace."""

    __route__ = "git"

    @POST("branches")
    async def create_branch(self, name: str, start: str = "HEAD") -> GitBranch:
        """Create a branch at a revision."""
        branch: GitBranch = await self.ctx.orbits.git.create_branch(name, start=start)
        return branch

    @DELETE("branches")
    async def delete_branch(self, name: str, force: bool = False) -> None:
        """Delete a branch."""
        await self.ctx.orbits.git.delete_branch(name, force=force)

    @POST("checkout")
    async def checkout(self, branch: str) -> None:
        """Check out a branch."""
        await self.ctx.orbits.git.checkout(branch)

    @POST("commits")
    async def commit(
        self, message: str, paths: list[str] | None = None, all_changes: bool = False
    ) -> GitCommit:
        """Commit the index, the given paths, or all changes."""
        commit: GitCommit = await self.ctx.orbits.git.commit(
            message, paths=paths or (), all_changes=all_changes
        )
        return commit

    @POST("merge")
    async def merge(self, branch: str) -> GitMerge:
        """Merge a branch into the checked-out one."""
        merge: GitMerge = await self.ctx.orbits.git.merge(branch)
        return merge

    @POST("merge/abort")
    async def abort_merge(self) -> None:
        """Go back to the state before a merge with conflicts."""
        await self.ctx.orbits.git.abort_merge()

    @POST("worktrees")
    async def create_worktree(self, branch: str, path: str, start: str = "HEAD") -> dict[str, Any]:
        """Check out a branch in a new folder."""
        return _worktree(await self.ctx.orbits.git.create_worktree(branch, path, start=start))

    @DELETE("worktrees")
    async def remove_worktree(self, path: str, force: bool = False) -> None:
        """Remove a worktree and its folder."""
        await self.ctx.orbits.git.remove_worktree(path, force=force)


def _worktree(item: Any) -> dict[str, Any]:
    return {
        "path": str(item.path),
        "commit": item.commit,
        "branch": item.branch,
        "locked": item.locked,
        "prunable": item.prunable,
        "main": item.main,
        "bare": item.bare,
        "new_branch": item.new_branch,
    }


__all__ = ["GitReads", "GitWrites"]
