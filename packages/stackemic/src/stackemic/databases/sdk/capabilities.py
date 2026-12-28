"""Typed capability declarations for Stackemic database adapters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ConstraintCapabilities:
    primary_key: bool
    not_null: bool
    unique: bool
    check: bool
    foreign_key: bool
    named: bool
    composite: bool


@dataclass(frozen=True)
class IndexCapabilities:
    unique: bool
    composite: bool
    partial: bool
    expression: bool


@dataclass(frozen=True)
class DatabaseCapabilities:
    backend: str
    constraints: ConstraintCapabilities
    indexes: IndexCapabilities
    alter_constraint: bool
    constraint_changes_require_table_rebuild: bool
    transactional_ddl: bool


__all__ = [
    "ConstraintCapabilities",
    "DatabaseCapabilities",
    "IndexCapabilities",
]
