"""Offline embedder that hashes text with SHA-256."""

from __future__ import annotations

import hashlib
from typing import List, Sequence

from ..execution import ProcessExecution, ThreadExecution
from ..identity import EmbeddingIdentity
from ..protocol import EmbedderSpec, EmbeddingBatch
from ._common import validate_positive_int


class DeterministicEmbedder:
    """Reproducible vectors from SHA-256, with no model and no network.

    Use it for offline development and tests.

    Args:
        dimensions: Output vector dimensions.
        query_prefix: Text added before every query.
        document_prefix: Text added before every document.
        batch_size: Texts per provider call.
        execution: `ThreadExecution()` or `ProcessExecution(...)`.
    """

    def __init__(
        self,
        dimensions: int = 384,
        *,
        query_prefix: str = "",
        document_prefix: str = "",
        batch_size: int = 64,
        execution: ThreadExecution | ProcessExecution = ThreadExecution(),
    ) -> None:
        self.dimensions = validate_positive_int("DeterministicEmbedder dimensions", dimensions)
        self._batch_size = validate_positive_int("DeterministicEmbedder batch_size", batch_size)
        self._execution = execution
        self._identity = EmbeddingIdentity(
            provider="stackemic",
            model="deterministic-sha256",
            revision="1",
            dimensions=self.dimensions,
            query_prefix=query_prefix,
            document_prefix=document_prefix,
        )

    @property
    def identity(self) -> EmbeddingIdentity:
        return self._identity

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def execution(self) -> ThreadExecution | ProcessExecution:
        return self._execution

    def spec(self) -> EmbedderSpec:
        return EmbedderSpec(
            f"{__name__}:{type(self).__name__}",
            {
                "dimensions": self.dimensions,
                "query_prefix": self._identity.query_prefix,
                "document_prefix": self._identity.document_prefix,
                "batch_size": self._batch_size,
            },
        )

    def load(self) -> None:
        """Nothing to load: the vectors come from a hash."""

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        return EmbeddingBatch([self._vector(text) for text in texts])

    def _vector(self, text: str) -> List[float]:
        digest = hashlib.sha256(text.encode()).digest()
        result: List[float] = []
        for i in range(self.dimensions):
            value = (
                (digest[i % 32] << 24)
                | (digest[(i + 1) % 32] << 16)
                | (digest[(i + 2) % 32] << 8)
                | digest[(i + 3) % 32]
            )
            result.append(value / 2**31 - 1)
        return result
