"""Path boundaries that respect the case rules of the file system."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice
from pathlib import Path


def _case_probes(root: Path) -> Iterator[Path]:
    """Existing paths whose name changes when its case is swapped, nearest to ``root`` first."""
    try:
        with os.scandir(root) as entries:
            yield from (Path(entry.path) for entry in islice(entries, 32))
    except OSError:
        pass
    yield root
    yield from root.parents


@lru_cache(maxsize=1024)
def ignores_case(root: Path) -> bool:
    """Whether the file system that holds ``root`` treats ``a`` and ``A`` as one name.

    The answer is found once for each root, from an existing path. It is ``False`` when no
    path can answer.
    """
    for probe in _case_probes(root):
        swapped = probe.with_name(probe.name.swapcase()) if probe.name else probe
        if swapped.name == probe.name:
            continue
        try:
            return os.path.samefile(probe, swapped)
        except FileNotFoundError:
            return False
        except OSError:
            continue
    return False


def _is_inside(path: Path, root: Path, *, ignore_case: bool) -> bool:
    if ignore_case:
        path, root = Path(str(path).casefold()), Path(str(root).casefold())
    return path == root or root in path.parents


def _absolute(value: str | Path, base: Path, *, follow_symlinks: bool) -> Path:
    path = base / Path(value).expanduser()
    return path.resolve() if follow_symlinks else Path(os.path.normpath(path))


@dataclass(frozen=True)
class WorkspaceRoot:
    """The resolved folder that an Orbit works in."""

    path: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path).expanduser().resolve())

    def resolve(self, value: str | Path = ".") -> Path:
        """Return an absolute path. A relative ``value`` starts at the workspace."""
        return _absolute(value, self.path, follow_symlinks=True)

    def contains(self, value: str | Path) -> bool:
        """Whether ``value`` is the workspace or is inside it, after symlinks are followed."""
        return _is_inside(self.resolve(value), self.path, ignore_case=ignores_case(self.path))

    def __str__(self) -> str:
        return str(self.path)


@dataclass(frozen=True)
class PathScope:
    """The part of a workspace that an operation can touch.

    A path is in the scope when it is inside ``root``, inside one of ``included`` when any is
    given, and outside every one of ``excluded``. Relative ``included`` and ``excluded`` paths
    start at ``root``.
    """

    root: Path
    included: tuple[Path, ...] = ()
    excluded: tuple[Path, ...] = ()

    def __post_init__(self) -> None:
        root = Path(self.root).expanduser().resolve()
        object.__setattr__(self, "root", root)
        for name in ("included", "excluded"):
            paths = tuple(
                _absolute(path, root, follow_symlinks=True) for path in getattr(self, name)
            )
            object.__setattr__(self, name, paths)
        for path in self.included:
            if not self._inside(path, root):
                raise ValueError(f"Included path is outside the scope root: {path}")

    @property
    def ignores_case(self) -> bool:
        return ignores_case(self.root)

    def _inside(self, path: Path, root: Path) -> bool:
        return _is_inside(path, root, ignore_case=self.ignores_case)

    def contains(self, value: str | Path, *, follow_symlinks: bool = True) -> bool:
        """Whether ``value`` is in the scope.

        With ``follow_symlinks=False`` a symlink is judged by where it is, not by its target.
        """
        path = _absolute(value, self.root, follow_symlinks=follow_symlinks)
        if not self._inside(path, self.root):
            return False
        if self.included and not any(self._inside(path, item) for item in self.included):
            return False
        return not any(self._inside(path, item) for item in self.excluded)


__all__ = ["PathScope", "WorkspaceRoot", "ignores_case"]
