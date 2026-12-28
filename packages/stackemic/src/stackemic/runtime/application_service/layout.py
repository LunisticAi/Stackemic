"""Layout contract of flat Stackemic applications.

A flat application keeps its interface modules ``app.py``, ``cli.py`` and ``mcp.py``
and all its code as flat modules in the project root; the wheel ships them in the
private payload of the application. A folder in the project root is never part of
that payload: an application module that imports one would work in an editable
install and fail after a wheel install.

An application with a package uses the src layout instead: its root is
``src/<package>/``, which holds the interface modules, and the project root holds
none. A root interface module that imports a ``src`` package is rejected.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path


class ApplicationLayoutError(LookupError):
    """An application imports code that its private payload does not ship."""


def application_root_modules(root: Path) -> frozenset[str]:
    """Return the module names of the flat Python files in ``root``."""

    return frozenset(
        path.stem for path in root.glob("*.py") if path.stem.isidentifier() and path.is_file()
    )


def require_application_layout(
    root: Path,
    *,
    shipped: Iterable[str] | None = None,
) -> None:
    """Reject flat application modules that import code a wheel would not ship.

    ``shipped`` names the root modules in the private payload; by default it is
    every root module.
    """

    modules = application_root_modules(root)
    shipped_modules = modules if shipped is None else frozenset(shipped)
    for name in sorted(shipped_modules & modules):
        for imported in _absolute_import_roots(root / f"{name}.py"):
            if imported in shipped_modules:
                continue
            if imported in modules:
                raise ApplicationLayoutError(
                    f"Application module '{name}.py' imports root module '{imported}.py', "
                    "which the wheel does not ship. Ship every root module in the private "
                    'payload with `include = ["/*.py"]` in '
                    "[tool.hatch.build.targets.wheel]."
                )
            if (root / "src" / imported).is_dir():
                raise ApplicationLayoutError(
                    f"Application module '{name}.py' imports '{imported}' from "
                    f"src/{imported}. The root of an application with a package is the "
                    f"package: move app.py, cli.py and mcp.py into src/{imported}/ and "
                    f"declare '{imported}.app:api' in "
                    '[project.entry-points."stackemic.apps"].'
                )
            if (root / imported).is_dir():
                raise ApplicationLayoutError(
                    f"Application module '{name}.py' imports '{imported}', a folder in the "
                    f"project root {root}. A wheel never ships a root folder: move the code "
                    f"to '{imported}.py' next to app.py, or use the src layout: move the "
                    f"package to 'src/{imported}' together with app.py, cli.py and mcp.py."
                )


def _absolute_import_roots(path: Path) -> tuple[str, ...]:
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        # The import itself reports an unreadable or invalid module.
        return ()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.partition(".")[0])
    return tuple(sorted(names))
