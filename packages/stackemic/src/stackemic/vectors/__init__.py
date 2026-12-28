"""Stackemic vector search primitives.

Provider-neutral types and protocol for vector database backends.

Quick Start:
    from stackemic.vectors.backend import VectorBackend

    class MyBackend:
        async def create_index(self, name, dimension, **config):
            ...

        # ... implement other VectorBackend methods
"""

from .backend import (
    VectorBackend,
    VectorCompatibilityError,
    VectorDimensionMismatchError,
    VectorError,
    VectorIndexNotFoundError,
    VectorRebuildRequiredError,
    VectorSearchError,
    VectorSearchModeError,
)
from .embedded import Embedded
from .embedded_sync import BackfillResult
from .identity import VectorSchemaIdentity, vector_schema_identity
from .model import Embed, Key, Revision, Scope, Tenant, Vector, VectorModel, VectorModelMetaError
from .provider import VectorBackendBuildResult, VectorBackendProvider
from .proxy import Vectors
from .query import RecordMatch, VectorQuery, VectorResource
from .rebuild import RebuildResult
from .results import IndexInfo, ScanPage, SearchResult, SearchResults
from .sync import ReconcileResult, VectorSync

__all__ = [
    "Vectors",
    "VectorBackendProvider",
    "VectorBackendBuildResult",
    "VectorBackend",
    "VectorError",
    "VectorIndexNotFoundError",
    "VectorDimensionMismatchError",
    "VectorCompatibilityError",
    "VectorRebuildRequiredError",
    "VectorSearchError",
    "VectorSearchModeError",
    "Vector",
    "VectorModel",
    "VectorModelMetaError",
    "VectorQuery",
    "RecordMatch",
    "VectorResource",
    "VectorSync",
    "ReconcileResult",
    "RebuildResult",
    "IndexInfo",
    "SearchResult",
    "SearchResults",
    "ScanPage",
    "VectorSchemaIdentity",
    "vector_schema_identity",
    "Key",
    "Revision",
    "Scope",
    "Tenant",
    "Embed",
    "Embedded",
    "BackfillResult",
]
