"""Provider-neutral vector backend protocol and error hierarchy.

Defines the interface that all vector database backends must implement.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol, runtime_checkable

from stackemic.core.errors import StackemicError

from .results import IndexInfo, ScanPage, SearchResults
from .results import SearchResult as SearchResult

if TYPE_CHECKING:
    from .query import VectorQuery


class VectorError(StackemicError):
    """Base error for vector backend operations."""

    status = 500
    code = "vector_error"


class VectorIndexNotFoundError(VectorError):
    """Raised when the requested vector index does not exist."""

    status = 404
    code = "vector_index_not_found"

    def __init__(self, index_name: str) -> None:
        super().__init__(f"Vector index '{index_name}' not found")
        self.index_name = index_name


class VectorDimensionMismatchError(VectorError):
    """Raised when vector dimensions do not match the index configuration."""

    status = 422
    code = "vector_dimension_mismatch"

    def __init__(self, expected: int, got: int) -> None:
        super().__init__(
            f"Vector dimension mismatch: expected {expected}, got {got}",
            details={"expected": expected, "got": got},
        )
        self.expected = expected
        self.got = got


class VectorSearchError(VectorError):
    """Raised when a vector search operation fails."""

    status = 500
    code = "vector_search_error"


class VectorSearchModeError(VectorError):
    """Raised when the vector backend does not support the requested search mode."""

    status = 422
    code = "vector_search_mode_unsupported"


class VectorCompatibilityError(VectorError):
    """Raised when persisted vector state does not match declared model identity."""

    status = 409
    code = "vector_compatibility_error"


class VectorRebuildRequiredError(VectorCompatibilityError):
    """Raised when an index was built with another embedding than the runtime uses."""

    status = 409
    code = "vector_rebuild_required"


@runtime_checkable
class VectorBackend(Protocol):
    """Protocol for vector database backends.

    Implement this interface to create custom vector backends.
    All methods are async for consistency.

    Example:
        class MemoryBackend:
            async def create_index(self, name, dimension, **config):
                ...

            async def query(self, query, **options):
                ...
    """

    async def create_index(
        self,
        name: str,
        dimension: int,
        metric: str = "cosine",
        **config: Any,
    ) -> IndexInfo:
        """Create a new vector index.

        Args:
            name: Index name.
            dimension: Vector dimension.
            metric: Distance metric (cosine, l2, ip).
            **config: Backend-specific configuration.

        Returns:
            IndexInfo for the created index.
        """
        ...

    async def delete_index(self, name: str) -> None:
        """Delete a vector index.

        Args:
            name: Index name to delete.

        Raises:
            VectorIndexNotFoundError: If the index does not exist.
        """
        ...

    async def ensure_fts_index(
        self,
        index_name: str,
        field: str,
        **config: Any,
    ) -> None:
        """Create the declared full-text index when it does not exist."""
        ...

    async def ensure_filter_indexes(
        self,
        index_name: str,
        indexes: Mapping[str, str],
    ) -> None:
        """Create the declared scalar indexes that serve filters, one per field.

        Args:
            index_name: Target index name.
            indexes: Field name to index kind, ``"btree"`` or ``"bitmap"``. An index of
                the declared kind is kept; an index of another kind on the field is replaced.

        Raises:
            VectorIndexNotFoundError: If the index does not exist.
            VectorError: If another kind of index, for example a full-text index, already
                uses the name of a filter index.
        """
        ...

    async def optimize_index(
        self,
        index_name: str,
        *,
        cleanup_older_than: Optional[timedelta] = None,
    ) -> None:
        """Refresh indexes and compact the files of an index after mutations.

        Args:
            index_name: Target index name.
            cleanup_older_than: Remove table versions older than this age. ``None`` keeps the
                backend default. A scan that started on a removed version cannot continue.
        """
        ...

    async def list_indexes(self) -> List[IndexInfo]:
        """List all vector indexes.

        Returns:
            List of IndexInfo for all existing indexes.
        """
        ...

    async def get_index_info(self, name: str) -> IndexInfo:
        """Get metadata about a specific index.

        Args:
            name: Index name.

        Returns:
            IndexInfo for the requested index.

        Raises:
            VectorIndexNotFoundError: If the index does not exist.
        """
        ...

    async def upsert_vectors(
        self,
        index_name: str,
        vectors: Iterable[Any],
        metadata: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> int:
        """Insert or update vectors in an index.

        Args:
            index_name: Target index name.
            vectors: Iterable of vectors.
            metadata: Optional iterable of metadata dicts per vector.

        Returns:
            Number of vectors upserted.
        """
        ...

    async def delete_vectors(
        self,
        index_name: str,
        ids: List[str],
        *,
        filters: Optional[Mapping[str, Any]] = None,
    ) -> int:
        """Delete vectors by ID from an index.

        The backend deletes in as few commits as it can: a large ``ids`` list is not one
        commit per ID.

        Args:
            index_name: Target index name.
            ids: List of vector IDs to delete.
            filters: Optional equality conditions, field to value. A row is deleted only when
                its ID is in ``ids`` and every condition holds, so a caller can restrict a
                delete to one tenant.

        Returns:
            Number of vectors deleted.
        """
        ...

    async def scan_rows(
        self,
        index_name: str,
        *,
        filters: Dict[str, Any],
        fields: List[str],
        page_size: int,
        cursor: Optional[str],
        snapshot: Optional[str],
    ) -> ScanPage[Dict[str, Any]]:
        """Read one page from an immutable backend snapshot."""
        ...

    async def query(
        self,
        query: "VectorQuery",
        **options: Any,
    ) -> SearchResults:
        """Execute a provider-neutral VectorQuery.

        Args:
            query: Immutable VectorQuery to execute.
            **options: Provider-neutral execution options such as
                ``include_vectors``.

        Returns:
            SearchResults with ranked results.
        """
        ...

    async def query_many(
        self,
        queries: Sequence["VectorQuery"],
        **options: Any,
    ) -> List[SearchResults]:
        """Execute correlated model-bound queries in input order."""
        ...


__all__ = [
    "VectorBackend",
    "VectorError",
    "VectorIndexNotFoundError",
    "VectorDimensionMismatchError",
    "VectorSearchError",
    "VectorSearchModeError",
    "VectorCompatibilityError",
    "VectorRebuildRequiredError",
]
