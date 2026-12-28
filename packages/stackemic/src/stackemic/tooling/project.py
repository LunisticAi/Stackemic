"""Run application commands of the global ``stackemic`` command in the project environment.

Commands such as ``run``, ``openapi``, ``cli``, and ``mcp`` import the application, so they
need the adapters, plugins, and other dependencies of its project. The global command does
not copy them. When the current folder or a parent has a ``pyproject.toml`` that requires
``stackemic`` or a ``stackemic-*`` package, the global command runs the same command again
through ``uv run --project <folder> stackemic ...``. Commands for the machine (``setup``,
``update``, ``uninstall``, ``init``), ``runtime`` commands, and ``--version`` or ``--help``
stay in the called environment: a runtime command acts on the runtime of the installation
that was called, whatever the current folder. ``mcp setup``, ``mcp remove``, and ``mcp config``
stay too: they write the coding agents of this machine and enter the project environment
themselves. The command of an environment that installs
a Stackemic application, such as an installed app, never hands off, so it never runs the
code of a source checkout. The handoff happens only from the console entry, never for
in-process callers.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement

from stackemic.packaging.entry_points import APPLICATIONS_ENTRY_POINT_GROUP

HANDOFF_ENV = "STACKEMIC_PROJECT_HANDOFF"
GLOBAL_COMMANDS = frozenset({"setup", "update", "uninstall", "init", "runtime"})
# These ``mcp`` commands write the coding agents of this machine and enter the project
# environment themselves.
GLOBAL_MCP_COMMANDS = frozenset({"setup", "remove", "config"})
PYPROJECT = "pyproject.toml"


def _requirements(data: Mapping[str, Any]) -> Iterator[str]:
    project = data.get("project") or {}
    yield from project.get("dependencies") or ()
    for group in (project.get("optional-dependencies") or {}).values():
        yield from group
    for group in (data.get("dependency-groups") or {}).values():
        yield from (item for item in group if isinstance(item, str))


def _requires_stackemic(data: Mapping[str, Any]) -> bool:
    for raw in _requirements(data):
        try:
            name = Requirement(str(raw)).name.lower().replace("_", "-")
        except InvalidRequirement:
            continue
        if name == "stackemic" or name.startswith("stackemic-"):
            return True
    return False


def find_project(start: Path) -> Path | None:
    """The folder of the nearest ``pyproject.toml`` when it requires Stackemic, else ``None``.

    The nearest ``pyproject.toml`` decides, as in uv: a file without Stackemic, or a file
    that cannot be read, stops the search.
    """
    for folder in (start, *start.parents):
        path = folder / PYPROJECT
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
            return None
        return folder if _requires_stackemic(data) else None
    return None


def installs_application() -> bool:
    """Whether this environment installs a Stackemic application, as an installed app does."""
    return any(True for _ in entry_points(group=APPLICATIONS_ENTRY_POINT_GROUP))


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def handoff_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    environ: Mapping[str, str],
    prefix: Path,
    uv: str | None,
    installs_application: Callable[[], bool],
) -> list[str] | None:
    """The ``uv run`` command for ``argv``, or ``None`` to run in this environment."""
    if not argv or argv[0].startswith("-") or argv[0] in GLOBAL_COMMANDS:
        return None
    if argv[0] == "mcp" and GLOBAL_MCP_COMMANDS.intersection(argv[1:2]):
        return None
    if environ.get(HANDOFF_ENV) or uv is None:
        return None
    root = find_project(cwd)
    if root is None or _inside(prefix, root) or installs_application():
        return None
    return [uv, "run", "--project", str(root), "stackemic", *argv]


def _execute(argv: list[str], env: dict[str, str]) -> int:
    if os.name != "nt":
        sys.stdout.flush()
        sys.stderr.flush()
        os.execvpe(argv[0], argv, env)
    return subprocess.run(argv, env=env, check=False).returncode


def run_in_project(argv: Sequence[str]) -> int | None:
    """Run ``argv`` in the project environment and return its exit code, or ``None``."""
    command = handoff_command(
        argv,
        cwd=Path.cwd(),
        environ=os.environ,
        prefix=Path(sys.prefix),
        uv=shutil.which("uv"),
        installs_application=installs_application,
    )
    if command is None:
        return None
    return _execute(command, {**os.environ, HANDOFF_ENV: "1"})


__all__ = [
    "GLOBAL_COMMANDS",
    "GLOBAL_MCP_COMMANDS",
    "HANDOFF_ENV",
    "find_project",
    "handoff_command",
    "installs_application",
    "run_in_project",
]
