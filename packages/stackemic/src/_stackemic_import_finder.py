"""Keep root application interface files from shadowing installed top-level modules.

A Stackemic application keeps its interface files ``mcp.py`` and ``cli.py`` at the project
root. Only the Stackemic file loader runs them, by file path, under a private module name.
Python puts the project root first on ``sys.path`` for ``python -c`` and for pytest, so a plain
``import mcp`` there would load the root interface file instead of the installed MCP SDK.

The ``stackemic-core`` distribution ships ``_stackemic_import_finder.pth``, which calls
:func:`install` at interpreter startup. The finder acts only on the top-level names in
:data:`INTERFACE_NAMES`. When the standard path search resolves one of them to a module file in
the editable source root of an installed distribution that declares
``stackemic.adapter-applications``, the finder searches ``sys.path`` without those roots. The
import then resolves to the installed module, or fails with ``ModuleNotFoundError``.

This module imports nothing from Stackemic: it runs at startup of every interpreter in an
environment that holds ``stackemic-core``. It also defers every import that the interpreter
has not loaded at startup to the first interface name lookup.
"""

from __future__ import annotations

import os
import sys
from importlib.machinery import ModuleSpec, PathFinder

# A local constant keeps ``typing`` out of interpreter startup; type checkers read it as usual.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import ModuleType

INTERFACE_NAMES = frozenset({"cli", "mcp"})
ADAPTER_APPLICATIONS_GROUP = "stackemic.adapter-applications"


class InterfaceFileFinder:
    """Meta path finder that skips root interface files of editable applications."""

    def __init__(self) -> None:
        self._roots: frozenset[str] | None = None

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        if path is not None or fullname not in INTERFACE_NAMES:
            return None
        spec = PathFinder.find_spec(fullname, None, target)
        if spec is None or spec.origin is None or spec.submodule_search_locations is not None:
            return None
        origin = os.path.realpath(spec.origin)
        if os.path.basename(origin) != f"{fullname}.py":
            return None
        roots = self._application_roots()
        if os.path.dirname(origin) not in roots:
            return None
        remaining = [
            entry
            for entry in sys.path
            if isinstance(entry, str) and os.path.realpath(entry or os.curdir) not in roots
        ]
        found = PathFinder.find_spec(fullname, remaining, target)
        if found is None:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return found

    def invalidate_caches(self) -> None:
        self._roots = None

    def _application_roots(self) -> frozenset[str]:
        if self._roots is None:
            self._roots = _editable_application_roots()
        return self._roots


def install() -> None:
    """Put one :class:`InterfaceFileFinder` first on ``sys.meta_path``."""

    if not any(isinstance(finder, InterfaceFileFinder) for finder in sys.meta_path):
        sys.meta_path.insert(0, InterfaceFileFinder())


def _editable_application_roots() -> frozenset[str]:
    from importlib.metadata import entry_points

    roots: set[str] = set()
    for entry_point in entry_points(group=ADAPTER_APPLICATIONS_GROUP):
        distribution = getattr(entry_point, "dist", None)
        root = _editable_root(distribution) if distribution is not None else None
        if root is not None:
            roots.add(root)
    return frozenset(roots)


def _editable_root(distribution: object) -> str | None:
    import json
    from urllib.parse import unquote, urlsplit

    read_text = getattr(distribution, "read_text", None)
    try:
        raw = read_text("direct_url.json") if callable(read_text) else None
        payload = json.loads(raw) if raw else None
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    directory = payload.get("dir_info")
    parsed = urlsplit(str(payload.get("url") or ""))
    if (
        not isinstance(directory, dict)
        or directory.get("editable") is not True
        or parsed.scheme != "file"
    ):
        return None
    url_path = parsed.path
    if parsed.netloc and parsed.netloc != "localhost":
        url_path = f"//{parsed.netloc}{url_path}"
    if os.name == "nt":
        from urllib.request import url2pathname

        local = url2pathname(url_path)
    else:
        local = unquote(url_path)
    return os.path.realpath(local)


__all__ = ["ADAPTER_APPLICATIONS_GROUP", "INTERFACE_NAMES", "InterfaceFileFinder", "install"]
