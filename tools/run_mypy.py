"""Run mypy with flat extension sources under their published import names."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_TARGETS = (
    "packages/stackemic/src",
    "packages/tooling/language-server/src",
    "packages/tooling/mcp-server/src",
)
EXTENSION_PACKAGES = (
    ("stackemic.adapters.cli", "packages/adapters/cli/src"),
    ("stackemic.adapters.fastapi", "packages/adapters/fastapi/src"),
    ("stackemic.adapters.fastmcp", "packages/adapters/fastmcp/src"),
    ("stackemic.adapters.iroh", "packages/adapters/iroh/src"),
    ("stackemic.adapters.lancedb", "packages/adapters/lancedb/src"),
    ("stackemic.adapters.sqlite_vectors", "packages/adapters/sqlite_vectors/src"),
    ("stackemic.adapters.starlette", "packages/adapters/starlette/src"),
    ("stackemic.adapters.swagger", "packages/adapters/swagger/src"),
    ("stackemic.adapters.webmcp", "packages/adapters/webmcp/src"),
    ("stackemic.plugins.audit", "packages/plugins/audit/src"),
    ("stackemic.plugins.auth", "packages/plugins/auth/src"),
    ("stackemic.plugins.caching", "packages/plugins/caching/src"),
    ("stackemic.plugins.events", "packages/plugins/events/src"),
    ("stackemic.plugins.idempotency", "packages/plugins/idempotency/src"),
    ("stackemic.plugins.push", "packages/plugins/push/src"),
    ("stackemic.plugins.logging", "packages/plugins/logging/src"),
    ("stackemic.plugins.middleware", "packages/plugins/middleware/src"),
    ("stackemic.plugins.ratelimit", "packages/plugins/ratelimit/src"),
    ("stackemic.plugins.soft_delete", "packages/plugins/soft_delete/src"),
    ("stackemic.plugins.telemetry", "packages/plugins/telemetry/src"),
    ("stackemic.plugins.timestamps", "packages/plugins/timestamps/src"),
    ("stackemic.orbits.commands", "packages/orbits/commands/src"),
    ("stackemic.orbits.files", "packages/orbits/files/src"),
    ("stackemic.orbits.git", "packages/orbits/git/src"),
    ("stackemic.orbits.projects", "packages/orbits/projects/src"),
)


def _logical_source_tree(root: Path) -> Path:
    for package_name, relative_source in EXTENSION_PACKAGES:
        target = root.joinpath(*package_name.split("."))
        source = (ROOT / relative_source).resolve()
        if not source.is_dir():
            raise FileNotFoundError(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
    return root


def _run(
    targets: tuple[str, ...],
    environment: dict[str, str],
    config_file: Path,
    cwd: Path,
) -> int:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--config-file",
            str(config_file),
            "--no-incremental",
            *targets,
        ],
        cwd=cwd,
        env=environment,
        check=False,
    ).returncode


def _extension_targets(logical_root: Path) -> tuple[str, ...]:
    """Return every logical extension source file with its package-relative path."""

    return tuple(str(path.relative_to(logical_root)) for path in sorted(logical_root.rglob("*.py")))


def main() -> int:
    build_root = ROOT / "build"
    build_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stackemic-mypy-", dir=build_root) as raw_root:
        logical_root = _logical_source_tree(Path(raw_root) / "packages")
        environment = os.environ.copy()
        mypy_path = [
            str(logical_root),
            *(str((ROOT / target).resolve()) for target in CORE_TARGETS),
        ]
        existing_mypy_path = environment.get("MYPYPATH")
        if existing_mypy_path:
            mypy_path.append(existing_mypy_path)
        environment["MYPYPATH"] = os.pathsep.join(mypy_path)

        targets = tuple(
            str((ROOT / target).resolve()) for target in CORE_TARGETS
        ) + _extension_targets(logical_root)
        return _run(
            targets,
            environment,
            ROOT / "pyproject.toml",
            logical_root,
        )


if __name__ == "__main__":
    raise SystemExit(main())
