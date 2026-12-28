"""Runtime project identity shared below runtime-catalog subsystems."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RuntimeProjectRef:
    key: str
    project_root: Path


def validate_project_key(project_key: str) -> str:
    if not isinstance(project_key, str) or not project_key.strip():
        raise ValueError("project_key must be a nonblank string")
    if project_key != project_key.strip():
        raise ValueError("project_key must not have surrounding whitespace")
    return project_key


def build_runtime_project_ref(
    project_key: str,
    project_root: Path,
) -> RuntimeProjectRef:
    return RuntimeProjectRef(
        key=validate_project_key(project_key), project_root=project_root.resolve()
    )


__all__ = ["RuntimeProjectRef", "build_runtime_project_ref"]
