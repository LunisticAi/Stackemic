"""Bind application-owned WebMCP and client definitions before publishing client artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from .file_exports import (
    _EXECUTION_LOCK,
    PRIVATE_NAMESPACE_PREFIX,
    application_source_module,
    execute_application_sibling,
)

# (output name, sibling file, noun in the "contains no registered" error)
_EXPORT_FILES = (
    ("webmcp", "webmcp.py", "WebMCP definition", "surfaces"),
    ("clients", "clients.py", "Client definition", "clients"),
)


def _has_registrations(interface: str, output: Any) -> bool:
    if interface == "clients":
        return bool(output.target.definitions())
    return callable(output.client_surfaces) and bool(output.client_surfaces())


def ensure_client_surface_exports(owner: Any) -> None:
    """Load the owner's WebMCP and client modules once, before sync or lifespan starts.

    A constructed app with no exported app.py is intentionally not associated
    with a sibling's webmcp.py or clients.py. Installed applications use their
    declared entry points; local development reads only the exported app's
    siblings. A missing sibling file is not an error.
    """
    with _EXECUTION_LOCK:
        loaded: set[str] = owner.__dict__.setdefault("_client_export_sources_loaded", set())
        for interface, filename, noun, plural in _EXPORT_FILES:
            output = getattr(owner, "outputs", {}).get(interface)
            if output is None or interface in loaded:
                continue
            if _has_registrations(interface, output):
                loaded.add(interface)
                continue
            module = application_source_module(owner)
            if module is None:
                continue
            if module.__name__.startswith(PRIVATE_NAMESPACE_PREFIX):
                from .app_registry import load_adapter_applications

                if not hasattr(owner, "adapter_application_exports"):
                    load_adapter_applications(owner.name, owner)
            else:
                source = Path(cast(str, module.__file__)).parent / filename
                if source.is_symlink():
                    raise ValueError(f"{noun} must be a regular file: {source}")
                if source.is_file():
                    execute_application_sibling(owner, module, interface, source, noun)
                    if not _has_registrations(interface, output):
                        raise ValueError(f"{noun} {source} contains no registered {plural}.")
            loaded.add(interface)


__all__ = ["ensure_client_surface_exports"]
