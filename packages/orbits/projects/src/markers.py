"""Files and folders that mark the root of a project."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal


@dataclass(frozen=True)
class Marker:
    """A path that only the root of a project has, such as ``pyproject.toml``."""

    path: str
    kind: Literal["file", "directory", "any"] = "any"

    def __post_init__(self) -> None:
        path = PurePosixPath(self.path)
        if path.is_absolute() or not path.parts or ".." in path.parts:
            raise ValueError(f"A marker is a path in the project folder: {self.path!r}")

    @classmethod
    def file(cls, path: str) -> Marker:
        return cls(path, "file")

    @classmethod
    def directory(cls, path: str) -> Marker:
        return cls(path, "directory")

    def find(self, folder: Path) -> Path | None:
        """Return the marker in ``folder``. A folder that cannot be read has no marker."""
        candidate = folder / self.path
        try:
            found = {
                "file": candidate.is_file,
                "directory": candidate.is_dir,
                "any": candidate.exists,
            }[self.kind]()
        except OSError:
            return None
        return candidate if found else None


__all__ = ["Marker"]
