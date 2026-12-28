from __future__ import annotations

from typing import Any, Mapping, Sequence, Type

from ...core.models.base import BaseModel
from .seeding import UNKNOWN_SEED_MODEL_ERROR, normalize_seed_mapping


def wire_runtime_seeds(
    instance: Any,
    *,
    seeds: Mapping[Type[BaseModel], Sequence[Mapping[str, Any]]] | None,
    persisted_models: Sequence[Type[BaseModel]],
    seed_profile: str,
    seed_on_startup: bool,
) -> None:
    instance.seeds_by_model = {}
    instance.seed_profile = str(seed_profile)
    instance.seed_on_startup = bool(seed_on_startup)

    normalized_seed_specs = normalize_seed_mapping(seeds or {})
    for spec in normalized_seed_specs:
        if not isinstance(spec.model, type) or not issubclass(spec.model, BaseModel):
            raise TypeError(UNKNOWN_SEED_MODEL_ERROR)
        if spec.model not in persisted_models:
            raise ValueError(UNKNOWN_SEED_MODEL_ERROR)
        instance.seeds_by_model[spec.model] = tuple(dict(row) for row in spec.rows)
