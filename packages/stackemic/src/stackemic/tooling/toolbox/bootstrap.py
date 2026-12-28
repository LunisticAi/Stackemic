"""Enter the selected project's Python environment without loading project source."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

TOOL_EXTRAS_ENVIRONMENT_KEY = "STACKEMIC_TOOL_EXTRAS"


def _project_argv(project: Path, neutral: str, argv: tuple[str, ...]) -> list[str]:
    """The toolbox command ``argv`` (group, command, arguments) in the project environment."""
    return [
        "uv",
        "run",
        "--project",
        str(project),
        "--directory",
        neutral,
        "python",
        "-I",
        "-m",
        "stackemic.tooling.toolbox.cli",
        *argv,
    ]


def run_project_output(project: Path, argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    """Run one adapter command in the environment of a checkout and capture its output."""
    with tempfile.TemporaryDirectory(prefix="stackemic-toolbox-") as neutral:
        return subprocess.run(
            _project_argv(project.resolve(), neutral, argv),
            cwd=neutral,
            capture_output=True,
            text=True,
            check=False,
        )


def bootstrap_project_command(
    project: Path,
    argv: tuple[str, ...],
    *,
    extras: tuple[str, ...] = (),
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    if project.is_symlink() or not project.is_dir() or not (project / "pyproject.toml").is_file():
        print("Toolbox requires a real project directory with pyproject.toml.", file=sys.stderr)
        return 2
    if len(argv) < 2 or any(not token or token.startswith("-") for token in argv[:2]):
        print("Toolbox requires a group and command.", file=sys.stderr)
        return 2
    if shutil.which("uv") is None:
        print("Toolbox requires uv.", file=sys.stderr)
        return 2
    project = project.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="stackemic-toolbox-") as neutral:
        try:
            result = run(
                _project_argv(project, neutral, (*argv[:2], str(project), *argv[2:])),
                cwd=Path(neutral),
                check=False,
                **(
                    {"env": {**os.environ, TOOL_EXTRAS_ENVIRONMENT_KEY: ",".join(extras)}}
                    if extras
                    else {}
                ),
            )
        except OSError as exc:
            print(f"Could not run project toolbox: {exc}", file=sys.stderr)
            return 1
        return result.returncode
