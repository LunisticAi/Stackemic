"""Find the files of an application that a worker and its pools need."""

from __future__ import annotations

import importlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from stackemic.runtime.application_service import file_exports
from stackemic.runtime.application_service.app_registry import (
    find_app_entry_point,
    load_installed_application,
)

from .declarations import ResolvedPools

_FILE_NAME = "workers.py"


@dataclass(frozen=True)
class ApplicationSource:
    """How a worker loads the application that the main process runs."""

    installed_name: str | None = None
    module_name: str | None = None
    path: str | None = None
    project_root: str | None = None

    def load(self) -> Any:
        application = self._load()
        found = str(application.project_root)
        if self.project_root is not None and found != self.project_root:
            # A relative database path would name another file in the worker.
            raise LookupError(
                f"The project root of a worker is {found}, not {self.project_root}. "
                "Set Stackemic(project_root=...)."
            )
        return application

    def _load(self) -> Any:
        if self.installed_name is not None:
            return load_installed_application(self.installed_name)
        assert self.module_name is not None and self.path is not None
        if self.module_name == "__main__":
            # ``spawn`` runs the script of the parent under this name.
            module = sys.modules["__mp_main__"]
        else:
            module = importlib.import_module(self.module_name)
        found = str(getattr(module, "__file__", None))
        if os.path.realpath(found) != self.path:
            raise LookupError(
                f"Module '{self.module_name}' of a worker is {found}, not {self.path}."
            )
        return getattr(module, file_exports.APPLICATION_EXPORT_NAME)


def application_source(instance: Any) -> ApplicationSource | None:
    """Return how to load ``instance`` again, or ``None`` without an exported ``app.py``."""

    module = file_exports.application_source_module(instance)
    if module is None:
        return None
    if module.__name__.startswith(file_exports.PRIVATE_NAMESPACE_PREFIX):
        return ApplicationSource(
            installed_name=str(instance.name), project_root=str(instance.project_root)
        )
    return ApplicationSource(
        module_name=module.__name__,
        path=os.path.realpath(cast(str, module.__file__)),
        project_root=str(instance.project_root),
    )


def load_worker_pools(instance: Any) -> ResolvedPools | None:
    """Load ``workers.py`` next to the exported ``app.py`` and resolve its pools.

    Return ``None`` for an application that has no ``workers.py``.
    """

    with file_exports._EXECUTION_LOCK:
        module = file_exports.application_source_module(instance)
        if module is None:
            return None
        source = Path(cast(str, module.__file__)).parent / _FILE_NAME
        if source.is_symlink():
            raise ValueError(f"Worker definition must be a regular file: {source}")
        if not source.is_file():
            return None
        with instance.workers.declaring():
            _execute(instance, module, source)
            if not instance.workers.declared:
                raise ValueError(f"Worker definition {source} declares no pool.")
    return cast(ResolvedPools, instance.workers.resolve())


def _execute(instance: Any, module: ModuleType, source: Path) -> None:
    name = module.__name__
    if not name.startswith(file_exports.PRIVATE_NAMESPACE_PREFIX):
        file_exports.execute_application_sibling(
            instance, module, "workers", source, "Worker definition"
        )
        return
    # A flat installed application runs under its private namespace.
    payload_key = name.removeprefix(file_exports.PRIVATE_NAMESPACE_PREFIX).partition(".")[0]
    file_exports._load_private_module(
        find_app_entry_point(instance.name).dist,
        payload_key,
        "workers",
        alias_name=file_exports.APPLICATION_MODULE_NAME,
        alias_module=module,
        cache=False,
    )


__all__ = ["ApplicationSource", "application_source", "load_worker_pools"]
