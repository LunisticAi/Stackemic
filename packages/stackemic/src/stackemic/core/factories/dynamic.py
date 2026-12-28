from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DynamicStackImport:
    path_template: str
    export: str | None = None
    optional: bool = False


def dynamic(path: str, export: str | None = None, optional: bool = False) -> DynamicStackImport:
    return DynamicStackImport(path_template=path, export=export, optional=optional)


__all__ = [
    "DynamicStackImport",
    "dynamic",
]
