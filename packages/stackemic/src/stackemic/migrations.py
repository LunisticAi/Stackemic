"""Helpers for the Alembic env.py of a Stackemic project.

from stackemic.migrations import connect, load_application, stackemic_metadata, stackemic_options
"""

from __future__ import annotations

from typing import Any

from alembic.config import Config

from .databases.migrations.config import APPLICATION_ATTRIBUTE
from .runtime.services.schema_management.environment import (
    connect,
    stackemic_metadata,
    stackemic_options,
)


def load_application(config: Config, spec: str) -> Any:
    """Return the application that Stackemic passed, or import spec (module:attribute)."""

    passed = config.attributes.get(APPLICATION_ATTRIBUTE)
    if passed is not None:
        return passed
    from .tooling.commands.run_loader import load_stackemic_instance

    return load_stackemic_instance(spec)


__all__ = ["connect", "load_application", "stackemic_metadata", "stackemic_options"]
