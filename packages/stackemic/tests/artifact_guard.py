from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

FORBIDDEN_ROOT_PATTERNS = ("tmpcache*", "*.db", ".stackemic-data")


@dataclass(frozen=True)
class ArtifactRoot:
    name: str
    path: Path


def default_cache_dir(repository_root: Path) -> Path:
    return repository_root / ".test-data" / "stackemic-cache"


def collect_unexpected_artifacts(
    roots: Iterable[ArtifactRoot],
) -> dict[str, tuple[Path, ...]]:
    artifacts: dict[str, tuple[Path, ...]] = {}
    for root in roots:
        matches = tuple(
            sorted(
                {path for pattern in FORBIDDEN_ROOT_PATTERNS for path in root.path.glob(pattern)}
            )
        )
        if matches:
            artifacts[root.name] = matches
    return artifacts


def artifact_failure_message(artifacts: dict[str, tuple[Path, ...]], *, stage: str) -> str:
    lines = [
        f"Unexpected test artifacts found {stage} test session.",
        "Tests must write generated state under .test-data/.",
    ]
    for root_name, paths in artifacts.items():
        lines.append(f"{root_name}:")
        lines.extend(f"  {path}" for path in paths)
    return "\n".join(lines)
