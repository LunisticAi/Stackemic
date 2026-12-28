"""Stackemic runtime orchestration package."""

from __future__ import annotations

from typing import Any

__all__ = [
    "FactoryRefreshFailed",
    "FactoryRefreshReceipt",
    "FactoryRevision",
    "FactoryRevisionMismatch",
    "FactoryRevisionSnapshot",
    "Stackemic",
    "sync",
]


def __getattr__(name: str) -> Any:  # pragma: no cover - lazy import bridge
    if name == "Stackemic":
        from .stackemic import Stackemic

        return Stackemic
    if name == "sync":
        from .codegen.artifacts.sync import sync

        return sync
    if name == "FactoryRefreshFailed":
        from .serve.live.factory_refresh import FactoryRefreshFailed

        return FactoryRefreshFailed
    if name == "FactoryRefreshReceipt":
        from .serve.live.factory_refresh import FactoryRefreshReceipt

        return FactoryRefreshReceipt
    if name == "FactoryRevision":
        from .serve.live.factory_refresh import FactoryRevision

        return FactoryRevision
    if name == "FactoryRevisionMismatch":
        from .serve.live.factory_refresh import FactoryRevisionMismatch

        return FactoryRevisionMismatch
    if name == "FactoryRevisionSnapshot":
        from .serve.live.factory_refresh import FactoryRevisionSnapshot

        return FactoryRevisionSnapshot
    raise AttributeError(f"module 'stackemic.runtime' has no attribute {name!r}")
