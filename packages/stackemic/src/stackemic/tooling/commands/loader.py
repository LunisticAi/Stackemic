"""Loader helpers for CLI command modules."""

from __future__ import annotations

import importlib
import inspect
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable, Iterator, List, Optional, Tuple


def import_project_module(name: str) -> ModuleType:
    """Import a module by name, also when it is in the current folder.

    A console script does not start from the project, unlike ``python -m``. The folder comes
    last, so a file in it cannot replace an installed module.
    """
    working_directory = os.getcwd()
    if working_directory not in sys.path:
        sys.path.append(working_directory)
    return importlib.import_module(name)


def _is_basemodel_class(obj: Any) -> bool:
    return (
        inspect.isclass(obj) and hasattr(obj, "get_config") and callable(getattr(obj, "get_config"))
    )


def _is_plugin_class(obj: Any) -> bool:
    return (
        inspect.isclass(obj)
        and hasattr(obj, "get_ingested_models")
        and callable(getattr(obj, "get_ingested_models"))
    )


def _import_stack_and_models(
    module_path: str, stack_factory_name: str, model_names: Optional[List[str]] = None
) -> Tuple[Any, List[Any]]:
    mod = import_project_module(module_path)
    if not hasattr(mod, stack_factory_name):
        raise SystemExit(
            f"Stack factory '{stack_factory_name}' not found in module '{module_path}'."
        )
    stack_factory = getattr(mod, stack_factory_name)

    models: List[Any] = []
    if model_names:
        for name in model_names:
            if not hasattr(mod, name):
                raise SystemExit(f"Model '{name}' not found in module '{module_path}'.")
            models.append(getattr(mod, name))
    else:
        candidates = [v for _k, v in vars(mod).items() if _is_basemodel_class(v)]
        local_candidates = [v for v in candidates if getattr(v, "__module__", None) == module_path]
        if local_candidates:
            candidates = local_candidates
        plugins = [v for _k, v in vars(mod).items() if _is_plugin_class(v)]
        local_plugins = [v for v in plugins if getattr(v, "__module__", None) == module_path]
        if local_plugins:
            plugins = local_plugins
        if not candidates:
            raise SystemExit("No StackemicModel classes discovered in the provided module.")
        models = []
        seen = set()
        for cand in candidates:
            key = f"{getattr(cand, '__module__', '')}:{getattr(cand, '__name__', repr(cand))}"
            if key in seen:
                continue
            seen.add(key)
            models.append(cand)
        if plugins:
            plugin = plugins[0]
            key = f"{getattr(plugin, '__module__', '')}:{getattr(plugin, '__name__', repr(plugin))}"
            if key not in seen:
                models.append(plugin)

    return stack_factory, models


def _resolve_stack_and_models(
    module: str, stack_factory_name: str, model_specs: Optional[Iterable[str]]
) -> Tuple[Any, List[Any]]:
    mod = import_project_module(module)
    if not hasattr(mod, stack_factory_name):
        raise SystemExit(f"Stack factory '{stack_factory_name}' not found in module '{module}'.")
    stack_factory = getattr(mod, stack_factory_name)

    if model_specs:
        from .catalog.load import _resolve_object

        resolved: List[Any] = []
        for spec in model_specs:
            resolved.append(_resolve_object(spec, default_module=module))
        return stack_factory, resolved
    _, auto_models = _import_stack_and_models(module, stack_factory_name, None)
    return stack_factory, auto_models


def _normalize_pythonpaths(raw_paths: Iterable[str], root: Path) -> Tuple[List[str], List[str]]:
    sys_entries: List[str] = []
    stored_entries: List[str] = []
    seen_sys: set[str] = set()
    seen_stored: set[str] = set()
    for raw in raw_paths:
        if not raw:
            continue
        candidate = Path(raw)
        if not candidate.is_absolute():
            stored = candidate.as_posix()
            resolved = (root / candidate).resolve()
        else:
            resolved = candidate.resolve()
            try:
                stored = resolved.relative_to(root).as_posix()
            except ValueError:
                stored = resolved.as_posix()
        sys_entry = str(resolved)
        if sys_entry not in seen_sys:
            sys_entries.append(sys_entry)
            seen_sys.add(sys_entry)
        if stored not in seen_stored:
            stored_entries.append(stored)
            seen_stored.add(stored)
    return sys_entries, stored_entries


@contextmanager
def _push_pythonpaths(sys_entries: Iterable[str]) -> Iterator[None]:
    inserted: List[str] = []
    try:
        for entry in sys_entries:
            if entry and entry not in sys.path:
                sys.path.insert(0, entry)
                inserted.append(entry)
        yield
    finally:
        for entry in inserted:
            try:
                sys.path.remove(entry)
            except ValueError:
                pass


__all__ = [
    "import_project_module",
    "_import_stack_and_models",
    "_resolve_stack_and_models",
    "_normalize_pythonpaths",
    "_push_pythonpaths",
]
