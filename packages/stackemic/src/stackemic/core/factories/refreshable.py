"""Class-level rules for Factories declared with refreshable=True."""

from __future__ import annotations

from typing import Any

from ..schema.model_graph import collect_persisted_models, is_vector_table
from .expand import FactoryExpansion, FactoryExpansionError

_ENDPOINTS_ONLY = "a refreshable Factory serves endpoints only."


def _owners(stack: type) -> tuple[Any, ...]:
    config_cls = getattr(stack, "_latest_subclass", None) or stack
    return tuple(
        owner
        for owner in (
            *tuple(getattr(config_cls, "_regular_models", ())),
            *tuple(getattr(config_cls, "_constellations", ())),
            *tuple(getattr(config_cls, "_surface_classes", ())),
            config_cls,
        )
        if isinstance(owner, type)
    )


def validate_refreshable_expansion(factory_cls: type, expansion: FactoryExpansion) -> None:
    name = factory_cls.__name__
    prefix = f"Factory '{name}' uses refreshable=True and"
    if getattr(factory_cls, "hotswap", False):
        raise FactoryExpansionError(f"{prefix} hotswap=True; {_ENDPOINTS_ONLY}")
    if expansion.orbits:
        raise FactoryExpansionError(f"{prefix} generates Orbits; {_ENDPOINTS_ONLY}")
    for stack in expansion.stacks:
        generated = f"{prefix} generates '{stack.__name__}', which declares"
        if is_vector_table(stack):
            table = getattr(stack, "__table__").name
            raise FactoryExpansionError(
                f"{generated} the vector table '{table}'; {_ENDPOINTS_ONLY}"
            )
        for model in collect_persisted_models([stack]):
            table = getattr(getattr(model, "__table__", None), "name", "")
            raise FactoryExpansionError(f"{generated} the table '{table}'; {_ENDPOINTS_ONLY}")
        if tuple(stack.get_plugins()) or tuple(stack.get_disabled_plugins()):
            raise FactoryExpansionError(
                f"{generated} stack plugins; a refreshable Factory inherits the application's plugins."
            )
        for owner in _owners(stack):
            for method in sorted(owner.get_job_methods()):
                raise FactoryExpansionError(f"{generated} the job '{method}'; {_ENDPOINTS_ONLY}")
            for method in sorted(owner.get_network_methods()):
                raise FactoryExpansionError(
                    f"{generated} the network task '{method}'; {_ENDPOINTS_ONLY}"
                )
            for method, info in sorted(owner.get_private_methods().items()):
                original: Any = info.get("original_method") if isinstance(info, dict) else None
                if getattr(original, "_stackemic_watch_metadata", None) is not None:
                    raise FactoryExpansionError(
                        f"{generated} the watched method '{method}'; {_ENDPOINTS_ONLY}"
                    )
