from __future__ import annotations

from typing import TYPE_CHECKING

from ..._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .base import Factory, FactoryMeta, OrbitTemplate, StackTemplate
    from .dynamic import DynamicStackImport, dynamic
    from .expand import (
        FactoryData,
        FactoryExpansion,
        FactoryExpansionError,
        expand_factory,
        load_factory_data,
    )

_EXPORTS = {
    "Factory": ".base:Factory",
    "FactoryMeta": ".base:FactoryMeta",
    "OrbitTemplate": ".base:OrbitTemplate",
    "StackTemplate": ".base:StackTemplate",
    "DynamicStackImport": ".dynamic:DynamicStackImport",
    "dynamic": ".dynamic:dynamic",
    "FactoryExpansion": ".expand:FactoryExpansion",
    "FactoryExpansionError": ".expand:FactoryExpansionError",
    "expand_factory": ".expand:expand_factory",
    "FactoryData": ".expand:FactoryData",
    "load_factory_data": ".expand:load_factory_data",
}

__all__ = [
    "Factory",
    "FactoryMeta",
    "DynamicStackImport",
    "dynamic",
    "FactoryExpansionError",
    "FactoryExpansion",
    "OrbitTemplate",
    "StackTemplate",
    "expand_factory",
    "FactoryData",
    "load_factory_data",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
