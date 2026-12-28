"""Vector search result types.

Provider-neutral result objects returned by vector backend operations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Generic, List, Optional, TypeVar

_T = TypeVar("_T")


@dataclass
class SearchResult:
    """A ranked result with a finite higher-is-better score in ``[-1, 1]``."""

    id: str
    score: float
    metadata: Dict[str, Any] = field(default_factory=dict)
    vector: Optional[List[float]] = None
    raw_score: Optional[float] = None
    metric: Optional[str] = None
    score_kind: str = "normalized_relevance"

    def __post_init__(self) -> None:
        if (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not math.isfinite(self.score)
            or not -1.0 <= self.score <= 1.0
        ):
            raise ValueError("SearchResult score must be finite and within [-1, 1]")
        if self.raw_score is not None and (
            isinstance(self.raw_score, bool)
            or not isinstance(self.raw_score, (int, float))
            or not math.isfinite(self.raw_score)
        ):
            raise ValueError("SearchResult raw_score must be finite when provided")


@dataclass
class SearchResults:
    """Collection of search results from a vector search."""

    results: List[SearchResult] = field(default_factory=list)
    total: int = 0

    def __post_init__(self) -> None:
        if self.total == 0 and self.results:
            object.__setattr__(self, "total", len(self.results))


@dataclass
class IndexInfo:
    """Metadata about a vector index."""

    name: str
    dimension: int
    metric: str = "cosine"
    vector_count: int = 0
    config: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScanPage(Generic[_T]):
    """One stable-snapshot scan page with an opaque continuation cursor."""

    items: List[_T]
    next_cursor: Optional[str]
    snapshot: str


__all__ = [
    "SearchResult",
    "SearchResults",
    "IndexInfo",
    "ScanPage",
]
