"""Lazy public exports for Stackemic packages.

Package ``__init__`` modules declare their public names here instead of importing
every implementation module. Importing one leaf module, such as the installed MCP
stdio bridge, then never loads the ORM, adapters, or server stacks.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from importlib import import_module
from types import ModuleType
from typing import Any


def lazy_exports(
    package: str,
    exports: Mapping[str, str],
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """Return ``__getattr__`` and ``__dir__`` for a package with lazy exports.

    ``exports`` maps each public name to ``"module"`` (export the module itself)
    or ``"module:attribute"``. Relative module names resolve against ``package``.
    A resolved value is cached in the package namespace.
    """

    def __getattr__(name: str) -> Any:
        target = exports.get(name)
        if target is None:
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        module_name, _, attribute = target.partition(":")
        module = import_module(module_name, package)
        value = getattr(module, attribute) if attribute else module
        setattr(sys.modules[package], name, value)
        return value

    def __dir__() -> list[str]:
        return sorted(set(vars(sys.modules[package])) | set(exports))

    _keep_exports_over_namesake_submodules(package, exports)
    return __getattr__, __dir__


def _keep_exports_over_namesake_submodules(package: str, exports: Mapping[str, str]) -> None:
    # Importing ``package.name`` binds that submodule as ``package.name``. When the
    # package exports a different object under the same name, that binding would
    # hide the export from ``__getattr__``, so the package ignores it.
    shadowed = frozenset(
        name
        for name, target in exports.items()
        if target.partition(":")[0] == f".{name}" and target.partition(":")[2]
    )
    if not shadowed:
        return
    module = sys.modules[package]

    def _is_namesake_submodule(name: str, value: Any) -> bool:
        return (
            name in shadowed
            and isinstance(value, ModuleType)
            and value.__name__ == f"{package}.{name}"
        )

    class _LazyExportPackage(ModuleType):
        def __setattr__(self, name: str, value: Any) -> None:
            if not _is_namesake_submodule(name, value):
                super().__setattr__(name, value)

    for name in shadowed:
        if _is_namesake_submodule(name, vars(module).get(name)):
            delattr(module, name)
    module.__class__ = _LazyExportPackage
