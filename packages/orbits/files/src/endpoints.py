"""Endpoints that the Files Orbit can publish."""

from __future__ import annotations

from stackemic import GET, BaseModel, Stack


class FileReads(Stack(BaseModel)):  # type: ignore[misc]  # Stack() builds the base class
    """List the files of the workspace."""

    __route__ = "files"

    @GET("")
    async def files(self, folder: str = ".", include_hidden: bool = False) -> list[str]:
        """List the files in a folder and below it."""
        return list(await self.ctx.orbits.files.files(folder, include_hidden=include_hidden))

    @GET("directories")
    async def directories(self, folder: str = ".", include_hidden: bool = False) -> list[str]:
        """List a folder and the folders below it that hold files."""
        return list(await self.ctx.orbits.files.directories(folder, include_hidden=include_hidden))


__all__ = ["FileReads"]
