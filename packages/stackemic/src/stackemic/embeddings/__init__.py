"""Text embedding: providers, identity, and the per-application runtime."""

from .cache import EmbeddingCache, MemoryEmbeddingCache, SQLiteEmbeddingCache
from .errors import EmbeddingError
from .execution import ProcessExecution, ThreadExecution
from .identity import EmbeddingIdentity
from .protocol import Embedder, EmbedderSpec, EmbeddingBatch, EmbeddingRole, build_embedder
from .providers import (
    DeterministicEmbedder,
    OpenAIEmbedder,
    SentenceTransformersEmbedder,
    TransformersEmbedder,
)
from .proxy import EmbeddingClient, Embeddings, SyncEmbeddingClient
from .runtime import EmbeddingRuntime
from .stats import EmbeddingCounters, EmbeddingStats

__all__ = [
    "EmbeddingCache",
    "EmbeddingClient",
    "Embeddings",
    "MemoryEmbeddingCache",
    "SQLiteEmbeddingCache",
    "SyncEmbeddingClient",
    "EmbeddingCounters",
    "EmbeddingRuntime",
    "EmbeddingStats",
    "DeterministicEmbedder",
    "OpenAIEmbedder",
    "SentenceTransformersEmbedder",
    "TransformersEmbedder",
    "Embedder",
    "EmbedderSpec",
    "EmbeddingBatch",
    "EmbeddingError",
    "EmbeddingIdentity",
    "EmbeddingRole",
    "ProcessExecution",
    "ThreadExecution",
    "build_embedder",
]
