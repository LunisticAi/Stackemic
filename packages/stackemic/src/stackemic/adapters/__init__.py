"""Adapter package exports."""

from __future__ import annotations

from pkgutil import extend_path
from typing import TYPE_CHECKING

from .._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .sdk import Adapter, AdapterContext, RuntimeBindings

__path__ = extend_path(__path__, __name__)

_EXPORTS = {
    "Adapter": ".sdk:Adapter",
    "AdapterContext": ".sdk:AdapterContext",
    "RuntimeBindings": ".sdk:RuntimeBindings",
}

__all__ = [
    "AdapterContext",
    "Adapter",
    "RuntimeBindings",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
