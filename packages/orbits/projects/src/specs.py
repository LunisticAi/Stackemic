"""Projects that the application declares."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ProjectSpec:
    """A project that needs no marker, or that has its own id, order, tags, or metadata."""

    path: str | Path
    """The folder, relative to the root project."""
    id: str | None = None
    """The default is the path."""
    enabled: bool = True
    order: int | None = None
    tags: tuple[str, ...] = ()
    metadata: Mapping[str, object] = field(default_factory=dict)


__all__ = ["ProjectSpec"]
