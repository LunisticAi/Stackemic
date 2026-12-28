"""Usage counters of the embedding runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


@dataclass
class EmbeddingCounters:
    """Usage of one registered embedding."""

    calls: int = 0
    texts: int = 0
    cache_hits: int = 0
    batches: int = 0
    tokens: int = 0
    errors: int = 0
    seconds: float = 0.0
    warm_ups: int = 0
    warm_up_seconds: float = 0.0
    """Seconds of the last warm-up that loaded a model."""


@dataclass(frozen=True)
class EmbeddingStats:
    """Snapshot of the counters of every registered embedding."""

    by_embedding: Mapping[str, EmbeddingCounters] = field(default_factory=dict)


__all__ = ["EmbeddingCounters", "EmbeddingStats"]
