from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence, Tuple, Type

from stackemic.runtime.services.sessions.config import open_session_lease

from ...core.models.base import BaseModel
from ...core.session import Session

UNKNOWN_SEED_MODEL_ERROR = "Seed model key must be a registered persisted model class."
INVALID_SEED_ROW_ERROR = "Seed rows must be mapping objects."


@dataclass(frozen=True)
class SeedSpec:
    model: Type[BaseModel]
    rows: Tuple[Mapping[str, Any], ...]


def normalize_seed_mapping(
    seed_map: Mapping[Type[BaseModel], Sequence[Mapping[str, Any]]],
) -> list[SeedSpec]:
    normalized: list[SeedSpec] = []
    for model, rows in dict(seed_map).items():
        if rows is None:
            raise TypeError(INVALID_SEED_ROW_ERROR)
        normalized_rows: list[Mapping[str, Any]] = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise TypeError(INVALID_SEED_ROW_ERROR)
            normalized_rows.append(dict(row))
        normalized.append(SeedSpec(model=model, rows=tuple(normalized_rows)))
    return normalized


def apply_seeds(
    instance: Any,
    *,
    profile: str = "default",
    session_factory: Optional[Callable[[], Any]] = None,
) -> None:
    if instance.seed_profile != str(profile):
        return
    if not instance.seeds_by_model:
        return
    resolved_factory = session_factory or instance.session_factory
    session, closer = open_session_lease(resolved_factory)
    try:
        with Session.use(session):
            for model, rows in instance.seeds_by_model.items():
                for row_index, row in enumerate(rows):
                    try:
                        Session.add(model(**dict(row)))
                    except Exception as exc:
                        row_repr = f"{row!r}"
                        raise RuntimeError(
                            f"Failed to construct row #{row_index} for {model.__name__}: {row_repr}"
                        ) from exc
                try:
                    Session.commit()
                except Exception as exc:
                    Session.rollback()
                    raise RuntimeError(
                        f"Failed to commit seeds for model {model.__name__}: {exc}"
                    ) from exc
    finally:
        closer()
