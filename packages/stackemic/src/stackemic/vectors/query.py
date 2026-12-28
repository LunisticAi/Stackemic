"""Immutable VectorQuery — builder DSL for vector search.

VectorQuery captures query parameters (mode, vector, filters, limit, etc.)
without executing. Each builder method returns a new frozen instance.

Execution methods delegate to the configured vector backend.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Type, cast

if TYPE_CHECKING:
    import pandas as pd  # type: ignore[import-untyped]

    from stackemic.embeddings.runtime import EmbeddingRuntime

    from .backend import VectorBackend
    from .model import VectorModel
    from .results import SearchResults

from stackemic.core.identity.tenancy import current_tenant, unqualify_tenant_identity
from stackemic.embeddings.proxy import Embeddings

from .backend import VectorDimensionMismatchError, VectorError
from .identity import vector_metric
from .proxy import Vectors
from .results import ScanPage

_FILTER_OPERATORS = {
    "eq": "$eq",
    "ne": "$ne",
    "in": "$in",
    "gt": "$gt",
    "gte": "$gte",
    "lt": "$lt",
    "lte": "$lte",
    "prefix": "$prefix",
    "contains": "$contains",
}


async def _require_query_compatible(backend: Any, model_cls: Any) -> None:
    """Refuse a query against an index built with another embedding than the runtime uses."""

    from .sync import VectorSync

    await VectorSync(backend, Embeddings.get()).require_query_compatible(model_cls)


@dataclass(frozen=True)
class RecordMatch:
    """One SQL row found through an embedded index, with its retrieval score."""

    record: Any
    score: float
    score_kind: str
    metric: Optional[str]


@dataclass(frozen=True)
class VectorQuery:
    """Immutable query specification for vector search.

    Build via chained builder methods:
        query = VectorQuery.from_model(MyModel).semantic([...]).limit(10)
        query = VectorQuery.from_model(MyModel).fts("hello world").where({"status": "active"})
        query = VectorQuery.from_model(MyModel).hybrid().select(["id", "text"])

    Attributes (all set via builder methods):
        _model_cls: Bound VectorModel subclass (set by ``from_model``).
        mode: "semantic" | "fts" | "hybrid" | None. Fuzzy search is an FTS
            query with explicit edit-distance options.
        vector: Query vector for semantic/hybrid search.
        vector_field: Embedding field name override.
        fts_query: Full-text search query text.
        fts_field: FTS column override.
        fts_fuzziness: Maximum Levenshtein edit distance for fuzzy FTS.
        fts_max_expansions: Maximum terms expanded by fuzzy FTS.
        filters: Dict of equality filters.
        select_fields: Projected field names (None = all fields).
        limit_count: Max result rows.
    """

    _model_cls: Optional[Type["VectorModel"]] = field(default=None, repr=False)

    mode: Optional[str] = None
    vector: Optional[List[float]] = None
    vector_field: Optional[str] = None
    fts_query: Optional[str] = None
    fts_field: Optional[str] = None
    fts_fuzziness: Optional[int] = None
    fts_max_expansions: Optional[int] = None
    filters: Optional[Dict[str, Any]] = None
    select_fields: Optional[List[str]] = None
    limit_count: Optional[int] = None

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def from_model(cls, model_cls: Type["VectorModel"]) -> "VectorQuery":
        """Create a query bound to a VectorModel subclass."""
        return cls(_model_cls=model_cls)

    # ------------------------------------------------------------------
    # Builders
    # ------------------------------------------------------------------

    def semantic(
        self,
        vector: List[float],
        field: Optional[str] = None,
    ) -> "VectorQuery":
        """Set semantic (vector) search mode.

        Args:
            vector: Query embedding vector.
            field: Embedding field name override. Uses the model's
                configured embedding field by default.
        """
        return replace(
            self,
            mode="semantic",
            vector=vector,
            vector_field=field or self.vector_field,
            fts_query=None,
            fts_field=None,
            fts_fuzziness=None,
            fts_max_expansions=None,
        )

    def fts(
        self,
        query: str,
        field: Optional[str] = None,
    ) -> "VectorQuery":
        """Set full-text search mode.

        Args:
            query: Text to search for.
            field: FTS column override.
        """
        return replace(
            self,
            mode="fts",
            vector=None,
            vector_field=None,
            fts_query=query,
            fts_field=field,
            fts_fuzziness=None,
            fts_max_expansions=None,
        )

    def fuzzy(
        self,
        query: str,
        field: Optional[str] = None,
        *,
        fuzziness: Optional[int] = None,
        max_expansions: Optional[int] = None,
    ) -> "VectorQuery":
        """Set typo-tolerant full-text search mode.

        Fuzzy search uses Levenshtein edit distance. The FTS field and defaults
        come from ``__vector__["fts"]`` unless explicitly supplied.
        """
        fts_config = _model_fts_config(self._model_cls)
        index_config = fts_config.get("index")
        if isinstance(index_config, dict) and index_config.get("stem") is True:
            raise VectorError("fuzzy() requires __vector__['fts']['index']['stem'] = False")
        resolved_field = field or fts_config.get("field")
        resolved_fuzziness = fuzziness if fuzziness is not None else fts_config.get("fuzziness", 1)
        resolved_max_expansions = (
            max_expansions if max_expansions is not None else fts_config.get("max_expansions", 50)
        )
        if not isinstance(query, str) or not query.strip():
            raise VectorError("fuzzy() requires a non-empty query string")
        if not isinstance(resolved_field, str) or not resolved_field:
            raise VectorError(
                "fuzzy() requires an FTS field argument or __vector__['fts']['field']"
            )
        if type(resolved_fuzziness) is not int or resolved_fuzziness not in {1, 2}:
            raise VectorError("fuzzy() fuzziness must be 1 or 2")
        if type(resolved_max_expansions) is not int or resolved_max_expansions <= 0:
            raise VectorError("fuzzy() max_expansions must be a positive integer")
        return replace(
            self,
            mode="fts",
            vector=None,
            vector_field=None,
            fts_query=query,
            fts_field=resolved_field,
            fts_fuzziness=resolved_fuzziness,
            fts_max_expansions=resolved_max_expansions,
        )

    def hybrid(
        self,
        vector: Optional[List[float]] = None,
        fts_query: Optional[str] = None,
    ) -> "VectorQuery":
        """Enable hybrid (semantic + FTS) search mode.

        Both vector and fts components must be set before execution.
        """
        return replace(
            self,
            mode="hybrid",
            vector=vector if vector is not None else self.vector,
            fts_query=fts_query if fts_query is not None else self.fts_query,
        )

    def where(
        self,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> "VectorQuery":
        """Add metadata filters.

        Supports both dict form and Stackemic-style keyword filters:
        ``.where({"kind": "doc"})`` or ``.where(kind="doc", path__prefix="docs/")``.
        """
        normalized = _normalize_filters(filters, kwargs)
        normalized = _trusted_vector_filters(self._model_cls, normalized)
        return replace(
            self,
            filters=normalized,
        )

    def where_any(self, *filters: Dict[str, Any]) -> "VectorQuery":
        """Add an OR group of metadata filters."""
        if not filters:
            raise VectorError("where_any() requires at least one filter")
        normalized = dict(self.filters or {})
        normalized["$or"] = [_normalize_filters(item) for item in filters]
        return replace(
            self,
            filters=normalized,
        )

    def select(self, fields: List[str]) -> "VectorQuery":
        """Project only the given field names in results."""
        return replace(
            self,
            select_fields=fields,
        )

    def limit(self, n: int) -> "VectorQuery":
        """Limit the maximum number of results."""
        return replace(
            self,
            limit_count=n,
        )

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def _model_payload(self, result: Any) -> Dict[str, Any]:
        payload = dict(result.metadata)
        payload["id"] = result.id
        return payload

    async def sources(
        self,
        backend: "Optional[VectorBackend]" = None,
    ) -> "SearchResults":
        """Execute the query and return raw SearchResults from the backend.

        Args:
            backend: Optional VectorBackend override. Uses the
                context-bound backend (``Vectors`` proxy) when omitted.

        Returns:
            SearchResults with ranked results from the backend.

        Raises:
            VectorError: If no model is bound or no search mode is set.
        """
        if self._model_cls is None:
            raise VectorError("VectorQuery has no bound model. Use .from_model() first.")
        if self.mode is None:
            raise VectorError(
                "No search mode set. Call .semantic(), .fts(), .fuzzy(), or .hybrid() first."
            )

        _backend = backend or Vectors.require_bound()
        query = _with_trusted_vector_tenant(self)
        await _require_query_compatible(_backend, self._model_cls)
        results = await _backend.query(query)
        _unqualify_vector_results(query._model_cls, results)
        return results

    async def all(
        self,
        backend: "Optional[VectorBackend]" = None,
    ) -> "List[VectorModel]":
        """Execute the query and return results as model instances.

        Args:
            backend: Optional VectorBackend override.

        Returns:
            List of VectorModel instances constructed from result metadata.
        """
        sr = await self.sources(backend)
        model_cls = cast("Type[VectorModel]", self._model_cls)
        return [model_cls(**self._model_payload(r)) for r in sr.results]

    async def first(
        self,
        backend: "Optional[VectorBackend]" = None,
    ) -> "Optional[VectorModel]":
        """Execute the query and return the first result, or None.

        When no explicit limit is set, automatically limits to 1
        for backend efficiency.

        Args:
            backend: Optional VectorBackend override.

        Returns:
            A VectorModel instance, or None if no results.
        """
        q = self if self.limit_count is not None else self.limit(1)
        sr = await q.sources(backend)
        if not sr.results:
            return None
        model_cls = cast("Type[VectorModel]", q._model_cls)
        return model_cls(**self._model_payload(sr.results[0]))

    async def rows(
        self,
        backend: "Optional[VectorBackend]" = None,
    ) -> "List[Dict[str, Any]]":
        """Execute the query and return results as dict rows.

        Each row contains the result metadata merged with the
        ``id`` and ``score`` from the search result.

        Args:
            backend: Optional VectorBackend override.

        Returns:
            List of dicts with result data.
        """
        sr = await self.sources(backend)
        return [{**r.metadata, "id": r.id, "score": r.score} for r in sr.results]

    async def to_pandas(
        self,
        backend: "Optional[VectorBackend]" = None,
    ) -> "pd.DataFrame":
        """Execute the query and return results as a pandas DataFrame.

        Args:
            backend: Optional VectorBackend override.

        Returns:
            pandas DataFrame with result rows.

        Raises:
            ImportError: If pandas is not installed.
        """
        try:
            import pandas as pd  # noqa: F811
        except ImportError:
            raise ImportError(
                "pandas is required for .to_pandas(). Install it with: pip install pandas"
            )
        sr = await self.sources(backend)
        return pd.DataFrame([{**r.metadata, "id": r.id, "score": r.score} for r in sr.results])


@dataclass(frozen=True)
class VectorResource:
    """Request-bound facade for querying one VectorModel resource."""

    model_cls: Type["VectorModel"]
    backend: "Optional[VectorBackend]" = None
    embeddings: "Optional[EmbeddingRuntime]" = None
    tenant_value: Optional[str] = None
    filters: Dict[str, Any] = field(default_factory=dict)
    query_text: Optional[str] = None
    query_vector: Optional[List[float]] = None
    fuzzy_search: bool = False
    fts_field: Optional[str] = None
    fts_fuzziness: Optional[int] = None
    fts_max_expansions: Optional[int] = None
    limit_count: Optional[int] = None
    select_fields: Optional[List[str]] = None

    @property
    def vector_spec(self) -> Dict[str, Any]:
        get_vector_spec = getattr(self.model_cls, "get_vector_spec", None)
        if callable(get_vector_spec):
            spec = get_vector_spec()
            if isinstance(spec, dict):
                return spec
        return {}

    @property
    def fts_config(self) -> Dict[str, Any]:
        value = self.vector_spec.get("fts")
        return dict(value) if isinstance(value, dict) else {}

    def tenant(self, value: str) -> "VectorResource":
        tenant_key = self.vector_spec.get("tenant_key")
        if not isinstance(tenant_key, str) or not tenant_key:
            raise VectorError(f"{self.model_cls.__name__} does not declare a Tenant[...] field")
        trusted = current_tenant()
        if trusted is not None and str(value) != trusted:
            raise VectorError("Client tenant override is forbidden")
        return self.where({tenant_key: value})

    def where(
        self,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> "VectorResource":
        merged = dict(self.filters)
        merged.update(_normalize_filters(filters, kwargs))
        merged = _trusted_vector_filters(self.model_cls, merged)
        return replace(
            self,
            filters=merged,
        )

    def where_any(self, *filters: Dict[str, Any]) -> "VectorResource":
        if not filters:
            raise VectorError("where_any() requires at least one filter")
        merged = dict(self.filters)
        merged["$or"] = [_normalize_filters(item) for item in filters]
        return replace(
            self,
            filters=merged,
        )

    def query(
        self,
        *,
        query: Optional[str] = None,
        query_vector: Optional[List[float]] = None,
    ) -> "VectorResource":
        return replace(
            self,
            query_text=query,
            query_vector=query_vector,
            fuzzy_search=False,
            fts_field=None,
            fts_fuzziness=None,
            fts_max_expansions=None,
        )

    def fuzzy(
        self,
        query: str,
        field: Optional[str] = None,
        *,
        fuzziness: Optional[int] = None,
        max_expansions: Optional[int] = None,
    ) -> "VectorResource":
        return replace(
            self,
            query_text=query,
            fuzzy_search=True,
            fts_field=field,
            fts_fuzziness=fuzziness,
            fts_max_expansions=max_expansions,
        )

    def limit(self, n: int) -> "VectorResource":
        return replace(
            self,
            limit_count=n,
        )

    def select(self, fields: List[str]) -> "VectorResource":
        return replace(
            self,
            select_fields=fields,
        )

    async def _embed_text(self, text: str) -> Optional[List[float]]:
        embedding_name = self.model_cls.get_embedding_name()
        if embedding_name is None:
            return None
        runtime = self._embedding_runtime(embedding_name)
        return (await runtime.embed(embedding_name, [text], role="query"))[0]

    def _embedding_runtime(self, embedding_name: str) -> "EmbeddingRuntime":
        runtime = self.embeddings or Embeddings.get()
        if runtime is None:
            raise VectorError(
                f"Text embedding {embedding_name!r} requires Stackemic(..., embeddings=...)"
            )
        return runtime

    def _semantic_query(self, vector: Sequence[float]) -> VectorQuery:
        dimension = self.model_cls.get_embedding_dimension()
        values = [float(value) for value in vector]
        if len(values) != dimension:
            raise VectorDimensionMismatchError(dimension, len(values))
        if any(not math.isfinite(value) for value in values):
            raise VectorError("Vector values must be finite numbers")
        if vector_metric(self.model_cls) == "cosine" and not any(values):
            raise VectorError("Cosine vectors must have non-zero norm")
        query = VectorQuery.from_model(self.model_cls).semantic(values)
        if self.filters:
            query = query.where(self.filters)
        if self.select_fields:
            query = query.select(self.select_fields)
        if self.limit_count is not None:
            query = query.limit(self.limit_count)
        return query

    async def _build_query(self) -> VectorQuery:
        q = VectorQuery.from_model(self.model_cls)
        text_vector = await self._embed_text(self.query_text) if self.query_text else None
        vector = self.query_vector or text_vector
        fts_field = self.fts_field or self.fts_config.get("field")
        if vector is not None and self.query_text and fts_field:
            if self.fuzzy_search:
                q = q.fuzzy(
                    self.query_text,
                    field=fts_field,
                    fuzziness=self.fts_fuzziness,
                    max_expansions=self.fts_max_expansions,
                ).hybrid(vector=vector)
            else:
                q = q.fts(self.query_text, field=fts_field).hybrid(vector=vector)
        elif vector is not None:
            if self.fuzzy_search:
                raise VectorError("Fuzzy resource search requires a configured FTS field")
            q = q.semantic(vector)
        elif self.query_text:
            if self.fuzzy_search:
                q = q.fuzzy(
                    self.query_text,
                    field=fts_field,
                    fuzziness=self.fts_fuzziness,
                    max_expansions=self.fts_max_expansions,
                )
            else:
                q = q.fts(self.query_text, field=fts_field)
        else:
            raise VectorError("VectorResource query requires query text or query_vector")

        if self.filters:
            q = q.where(self.filters)
        if self.select_fields:
            q = q.select(self.select_fields)
        if self.limit_count is not None:
            q = q.limit(self.limit_count)
        return q

    async def search(self) -> "SearchResults":
        query = await self._build_query()
        return await query.sources(self.backend)

    async def records(self) -> "List[RecordMatch]":
        """Search, then load the SQL rows of the matches, in result order.

        Matches whose SQL row no longer exists are dropped.
        """

        from sqlalchemy import select

        from stackemic.core.session.proxy import Session

        from .embedded_models import source_model_of

        source: Any = source_model_of(self.model_cls)
        if source is None:
            raise VectorError("records() needs an embedded index")
        results = await self.search()
        if not results.results:
            return []
        key = next(iter(source.__table__.primary_key.columns))
        key_type = key.type.python_type
        wanted = [key_type(result.id) for result in results.results]
        rows = Session.execute(select(source).where(getattr(source, key.name).in_(wanted)))
        by_id = {str(getattr(row, key.name)): row for row in rows.scalars().all()}
        return [
            RecordMatch(by_id[result.id], result.score, result.score_kind, result.metric)
            for result in results.results
            if result.id in by_id
        ]

    async def search_many(
        self,
        *,
        texts: Optional[Sequence[str]] = None,
        vectors: Optional[Sequence[Sequence[float]]] = None,
    ) -> "List[SearchResults]":
        """Run one correlated semantic batch with shared filters and limit."""

        if (texts is None) == (vectors is None):
            raise ValueError("search_many() requires exactly one of texts or vectors")
        backend = self.backend or Vectors.require_bound()
        if texts is not None:
            normalized_texts = list(texts)
            if not normalized_texts:
                return []
            if any(not isinstance(text, str) or not text.strip() for text in normalized_texts):
                raise ValueError("search_many() texts must contain non-empty strings")
            embedding_name = self.model_cls.get_embedding_name()
            if embedding_name is None:
                raise VectorError(
                    f"{self.model_cls.__name__} does not select a named text embedding"
                )
            resolved_vectors = await self._embedding_runtime(embedding_name).embed(
                embedding_name, normalized_texts, role="query"
            )
            if len(resolved_vectors) != len(normalized_texts):
                raise VectorError("Embedding batch result count does not match input count")
        else:
            resolved_vectors = [list(vector) for vector in vectors or ()]
            if not resolved_vectors:
                return []

        queries = [self._semantic_query(vector) for vector in resolved_vectors]
        await _require_query_compatible(backend, self.model_cls)
        results = await backend.query_many(queries)
        if len(results) != len(queries):
            raise VectorError("Vector batch result count does not match input count")
        for result in results:
            _unqualify_vector_results(self.model_cls, result)
        return list(results)

    async def scan(
        self,
        *,
        page_size: int = 1_000,
        cursor: Optional[str] = None,
        snapshot: Optional[str] = None,
    ) -> "ScanPage[VectorModel]":
        """Read one typed page from a stable model-bound snapshot."""

        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size <= 0:
            raise ValueError("scan() page_size must be a positive integer")
        backend = self.backend or Vectors.require_bound()
        filters = _trusted_vector_filters(self.model_cls, dict(self.filters))
        fields = _model_scan_fields(self.model_cls)
        page = await backend.scan_rows(
            self.model_cls.resolve_tablename(),
            filters=filters,
            fields=fields,
            page_size=page_size,
            cursor=cursor,
            snapshot=snapshot,
        )
        items = [_model_from_scan_row(self.model_cls, row) for row in page.items]
        return ScanPage(
            items=items,
            next_cursor=page.next_cursor,
            snapshot=page.snapshot,
        )

    async def export(self, *, page_size: int = 1_000) -> "List[VectorModel]":
        """Export every typed row from one immutable backend snapshot."""

        return [row async for row in self.iter_rows(page_size=page_size)]

    async def iter_rows(self, *, page_size: int = 1_000) -> "AsyncIterator[VectorModel]":
        """Stream typed rows page by page from one immutable backend snapshot."""

        cursor: Optional[str] = None
        snapshot: Optional[str] = None
        while True:
            page = await self.scan(
                page_size=page_size,
                cursor=cursor,
                snapshot=snapshot,
            )
            if snapshot is not None and page.snapshot != snapshot:
                raise VectorError("Vector scan snapshot changed during export")
            snapshot = page.snapshot
            for item in page.items:
                yield item
            cursor = page.next_cursor
            if cursor is None:
                return

    async def rows(self) -> "List[Dict[str, Any]]":
        query = await self._build_query()
        return await query.rows(self.backend)


__all__ = [
    "VectorQuery",
    "VectorResource",
]


def _normalize_filters(
    filters: Optional[Dict[str, Any]] = None,
    kwargs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if filters is None:
        raw: Dict[str, Any] = {}
    elif isinstance(filters, dict):
        raw = dict(filters)
    else:
        raise TypeError("Vector filters must be a dict or keyword arguments")
    if kwargs:
        raw.update(kwargs)

    normalized: Dict[str, Any] = {}
    for key, value in raw.items():
        if key == "$or":
            if not isinstance(value, (list, tuple)):
                raise TypeError("$or vector filters must be a list of filter dicts")
            normalized[key] = [_normalize_filters(item) for item in value]
            continue
        field, operator = _split_filter_operator(key)
        if operator is None:
            normalized[field] = value
            continue
        if operator == "isnull":
            normalized[field] = None if value else {"$ne": None}
            continue
        _merge_operator_filter(normalized, field, _FILTER_OPERATORS[operator], value)
    return normalized


def _model_fts_config(model_cls: Optional[Type["VectorModel"]]) -> Dict[str, Any]:
    if model_cls is None:
        return {}
    get_vector_spec = getattr(model_cls, "get_vector_spec", None)
    if not callable(get_vector_spec):
        return {}
    spec = get_vector_spec()
    if not isinstance(spec, dict):
        return {}
    fts = spec.get("fts")
    return dict(fts) if isinstance(fts, dict) else {}


def _split_filter_operator(key: str) -> tuple[str, Optional[str]]:
    if "__" not in key:
        return key, None
    field, operator = key.rsplit("__", 1)
    if operator == "isnull" or operator in _FILTER_OPERATORS:
        if not field:
            raise ValueError(f"Invalid vector filter key: {key!r}")
        return field, operator
    return key, None


def _merge_operator_filter(
    filters: Dict[str, Any],
    field: str,
    operator: str,
    value: Any,
) -> None:
    current = filters.get(field)
    if isinstance(current, dict):
        updated = dict(current)
    elif current is None and field not in filters:
        updated = {}
    else:
        updated = {"$eq": current}
    updated[operator] = value
    filters[field] = updated


def _vector_tenant_key(model_cls: Any) -> str | None:
    if model_cls is None:
        return None
    get_vector_spec = getattr(model_cls, "get_vector_spec", None)
    spec = get_vector_spec() if callable(get_vector_spec) else getattr(model_cls, "__vector__", {})
    if not isinstance(spec, dict):
        return None
    key = spec.get("tenant_key")
    return key if isinstance(key, str) and key else None


def _model_scan_fields(model_cls: Type["VectorModel"]) -> List[str]:
    fields = getattr(model_cls, "__fields__", {}) or {}
    local_annotations = getattr(model_cls, "__annotations__", {}) or {}
    return [
        name
        for name in fields
        if not name.startswith("_")
        and (name not in {"created_at", "updated_at"} or name in local_annotations)
    ]


def _model_from_scan_row(
    model_cls: Type["VectorModel"],
    row: Dict[str, Any],
) -> "VectorModel":
    payload = dict(row)
    tenant = current_tenant()
    tenant_key = _vector_tenant_key(model_cls)
    if tenant is not None and tenant_key is not None:
        spec = model_cls.get_vector_spec()
        identity_key = spec.get("upsert_key", "id")
        for key in {"id", identity_key}:
            value = payload.get(key)
            if value is not None:
                payload[key] = unqualify_tenant_identity(tenant, value)
    return model_cls(**payload)


def _trusted_vector_filters(
    model_cls: Any,
    filters: Dict[str, Any],
) -> Dict[str, Any]:
    tenant = current_tenant()
    key = _vector_tenant_key(model_cls)
    if key is None:
        return filters
    if tenant is None:
        raise VectorError("Tenant-scoped vector models require a trusted tenant context")
    _reject_vector_tenant_override(filters, key, tenant)
    constrained = dict(filters)
    constrained[key] = tenant
    return constrained


def _reject_vector_tenant_override(filters: Dict[str, Any], key: str, tenant: str) -> None:
    if key in filters:
        supplied = filters[key]
        if isinstance(supplied, dict):
            supplied = supplied.get("$eq")
        if supplied is not None and str(supplied) != tenant:
            raise VectorError("Client tenant override is forbidden")
    branches = filters.get("$or", [])
    if isinstance(branches, (list, tuple)):
        for branch in branches:
            if isinstance(branch, dict):
                _reject_vector_tenant_override(branch, key, tenant)


def _with_trusted_vector_tenant(query: VectorQuery) -> VectorQuery:
    filters = _trusted_vector_filters(query._model_cls, dict(query.filters or {}))
    if filters == (query.filters or {}):
        return query
    return replace(query, filters=filters)


def _unqualify_vector_results(model_cls: Any, results: Any) -> None:
    tenant = current_tenant()
    if tenant is None or _vector_tenant_key(model_cls) is None:
        return
    spec = model_cls.get_vector_spec()
    upsert_key = spec.get("upsert_key") if isinstance(spec, dict) else None
    for result in getattr(results, "results", ()):
        result.id = unqualify_tenant_identity(tenant, result.id)
        if isinstance(upsert_key, str) and upsert_key in result.metadata:
            result.metadata[upsert_key] = unqualify_tenant_identity(
                tenant,
                result.metadata[upsert_key],
            )
