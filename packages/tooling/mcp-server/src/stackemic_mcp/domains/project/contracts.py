"""Contracts owned by project analysis tools."""

from __future__ import annotations

from typing import TypeAlias

ProjectResult: TypeAlias = dict[str, object]
GraphKind: TypeAlias = str

__all__ = ["GraphKind", "ProjectResult"]
