"""Embedder protocol and the picklable spec that rebuilds an embedder in a worker."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Protocol, Sequence, runtime_checkable

from .errors import EmbeddingError
from .execution import ProcessExecution, ThreadExecution
from .identity import EmbeddingIdentity

EmbeddingRole = Literal["query", "document"]


@dataclass(frozen=True)
class EmbeddingBatch:
    """Vectors for one provider call, with the token count when the provider reports it."""

    vectors: list[list[float]]
    token_count: int | None = None


@dataclass(frozen=True)
class EmbedderSpec:
    """Picklable recipe: import `factory` ("package.module:ClassName") and call it with `options`."""

    factory: str
    options: Mapping[str, Any]


@runtime_checkable
class Embedder(Protocol):
    """Blocking text embedder. The runtime owns roles, batching, caching, and threads."""

    @property
    def identity(self) -> EmbeddingIdentity: ...

    @property
    def batch_size(self) -> int: ...

    @property
    def execution(self) -> ThreadExecution | ProcessExecution: ...

    def spec(self) -> EmbedderSpec: ...

    def load(self) -> None:
        """Load the model or client now, so the next `embed()` call does not wait for it.

        A remote provider builds its client and sends no request. Calling it again does nothing.
        """
        ...

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        """Embed already-prefixed texts; return exactly one vector per text."""
        ...


def build_embedder(spec: EmbedderSpec) -> Embedder:
    """Build an embedder from its spec."""

    module_name, separator, attribute = spec.factory.partition(":")
    if not separator or not module_name or not attribute:
        raise EmbeddingError(
            f"Embedder factory {spec.factory!r} must look like 'package.module:ClassName'",
            code="embedding_not_spawnable",
        )
    factory = getattr(importlib.import_module(module_name), attribute)
    embedder = factory(**dict(spec.options))
    if not isinstance(embedder, Embedder):
        raise EmbeddingError(
            f"Embedder factory {spec.factory!r} did not build a stackemic.embeddings.Embedder",
            code="embedding_not_spawnable",
        )
    return embedder


__all__ = ["Embedder", "EmbedderSpec", "EmbeddingBatch", "EmbeddingRole", "build_embedder"]
