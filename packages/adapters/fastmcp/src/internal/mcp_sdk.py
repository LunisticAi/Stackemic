"""Import the installed MCP SDK when a project file has its name."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path


def load_installed_mcp_sdk() -> None:
    """Load the ``mcp`` package before a project ``mcp.py`` can take its name.

    A Stackemic project keeps its MCP export in ``mcp.py``. Python puts the project folder
    first on ``sys.path`` for a script, for ``python -m``, and for the ``alembic`` command, so
    ``import mcp`` in FastMCP would run that file. This function imports the package without
    that folder. It does nothing when no project file hides the package.
    """

    if "mcp" in sys.modules:
        return
    search_path = list(sys.path)
    try:
        while (folder := _folder_of_a_module_file()) is not None:
            visible = [entry for entry in sys.path if Path(entry or ".").resolve() != folder]
            if len(visible) == len(sys.path):
                return
            sys.path[:] = visible
        if sys.path != search_path:
            importlib.import_module("mcp")
    finally:
        sys.path[:] = search_path


def _folder_of_a_module_file() -> Path | None:
    """The folder of a plain ``mcp.py``; ``None`` for a package or for no module."""

    spec = importlib.util.find_spec("mcp")
    if spec is None or spec.submodule_search_locations is not None or not spec.origin:
        return None
    return Path(spec.origin).resolve().parent


__all__ = ["load_installed_mcp_sdk"]
