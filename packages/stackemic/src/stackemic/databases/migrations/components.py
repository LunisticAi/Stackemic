"""Names, hooks, and options that identify Stackemic's Alembic revisions and tables."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from stackemic.core.models.orm import ModelEnum

VERSION_TABLE = "alembic_version"
# The Stackemic framework revisions, as an Alembic package-resource version location.
FRAMEWORK_VERSION_LOCATION = "stackemic.databases.migrations:framework"
RESERVED_TABLE_PREFIX = "_stackemic_"
# Alembic 1.19 compares named CHECK constraints. A model never has to spell the constraints that
# a revision declares, so that comparison stays off: a model and a revision that agree on tables,
# columns, types, and indexes agree.
AUTOGENERATE_PLUGINS = ("alembic.autogenerate.*", "~alembic.autogenerate.checkconstraint_byname")


def _table_name(object_: Any, name: str | None, type_: str) -> str:
    table_name = name if type_ == "table" else getattr(getattr(object_, "table", None), "name", "")
    return str(table_name or "")


def include_application_object(
    object_: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """Alembic `include_object` hook: Stackemic-owned tables are never part of the application."""

    return not _table_name(object_, name, type_).startswith(RESERVED_TABLE_PREFIX)


def include_object_excluding(excluded: frozenset[str]) -> Callable[..., bool]:
    """An `include_object` hook that also leaves out the tables of other revision histories."""

    def include(
        object_: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
    ) -> bool:
        if _table_name(object_, name, type_) in excluded:
            return False
        return include_application_object(object_, name, type_, reflected, compare_to)

    return include


def render_item(type_: str, obj: object, autogen_context: Any) -> str | bool:
    """Alembic render_item hook: import the module of a custom column type.

    Alembic renders a type of another package as package.module.Type(...) and adds no import.
    """

    if type_ == "type":
        if isinstance(obj, ModelEnum):  # A revision needs only the database type.
            return f"sa.{repr(obj).replace(type(obj).__name__, 'Enum', 1)}"
        module = type(obj).__module__
        if not module.startswith(("sqlalchemy", "builtins")):
            autogen_context.imports.add(f"import {module}")
    return False
