"""Re-embed a vector index after its embedding identity changed.

The rebuild is crash safe. It copies every row, with a new vector, into a staging index
named `<index>__rebuild`, and only then replaces the index with the staging rows. A staging
index with the expected embedding fingerprint next to an index that is missing or already new
therefore always holds a complete copy, and an interrupted rebuild resumes from it. A rebuild
of an index that already uses the runtime embedding changes nothing, so it never creates a
staging index next to a current index.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, AsyncIterator, Dict, List, Optional, Type

from stackemic.core.identity.tenancy import current_tenant

from .backend import VectorError, VectorIndexNotFoundError
from .model import VectorModel
from .results import IndexInfo

if TYPE_CHECKING:
    from .sync import VectorSync

_STAGING_SUFFIX = "__rebuild"


@dataclass(frozen=True)
class RebuildResult:
    """Outcome of `Vectors.rebuild`: rows re-embedded, and whether a staging copy was reused."""

    rows: int
    resumed: bool


async def rebuild_index(
    sync: "VectorSync",
    model_cls: Type[VectorModel],
    *,
    page_size: int,
) -> RebuildResult:
    """Re-embed the index of `model_cls` with the embedding of the bound runtime."""

    from .sync import _expected_schema_field_names, _model_has_fts, forget_query_compatibility

    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size <= 0:
        raise ValueError("rebuild() page_size must be a positive integer")
    if current_tenant() is not None:
        raise VectorError("Vectors.rebuild() must run outside a tenant context")
    text_field = model_cls._get_role_fields().get("text_field")
    embedding_name = model_cls.get_embedding_name()
    if text_field is None or embedding_name is None:
        raise VectorError(
            f"{model_cls.__name__} has no Embed[...] text field; there is nothing to re-embed"
        )
    embeddings = sync.embeddings
    if embeddings is None or embedding_name not in embeddings.names:
        raise VectorError(
            f"Text embedding {embedding_name!r} requires Stackemic(..., embeddings=...)"
        )
    backend = sync.backend
    plan = sync._create_plan(model_cls)
    logical = plan.index_name
    staging = f"{logical}{_STAGING_SUFFIX}"
    vector_field = model_cls.get_embedding_field()
    expected = embeddings.identity(embedding_name).fingerprint
    scan_fields = sorted(_expected_schema_field_names(model_cls) - {vector_field})
    forget_query_compatibility(backend, logical)

    async def info_of(name: str) -> Optional[IndexInfo]:
        try:
            return await backend.get_index_info(name)
        except VectorIndexNotFoundError:
            return None

    def fingerprint_of(info: Optional[IndexInfo]) -> Optional[str]:
        config = info.config if info is not None and isinstance(info.config, dict) else {}
        return config.get("embedding_fingerprint")

    async def drop(name: str) -> None:
        try:
            await backend.delete_index(name)
        except VectorIndexNotFoundError:
            pass

    async def create(name: str) -> None:
        await backend.create_index(
            name=name, dimension=plan.dimension, metric=plan.metric, **plan.config
        )

    staging_info = await info_of(staging)
    logical_info = await info_of(logical)
    resumed = (
        staging_info is not None
        and fingerprint_of(staging_info) == expected
        and (logical_info is None or fingerprint_of(logical_info) == expected)
    )

    if not resumed and logical_info is not None and fingerprint_of(logical_info) == expected:
        # The index already uses the runtime embedding. A staging index next to it is a
        # leftover that is not a complete copy, so it must never replace the index.
        if staging_info is not None:
            await drop(staging)
        return RebuildResult(0, False)

    rows = 0
    if not resumed:
        if staging_info is not None:
            await drop(staging)
        if logical_info is None:
            await sync.ensure_schema(model_cls)
            return RebuildResult(0, False)
        await create(staging)
        async for page_rows in _scan(backend, logical, scan_fields, page_size):
            texts = [str(row.get(text_field) or "") for row in page_rows]
            vectors = await embeddings.embed(embedding_name, texts, role="document")
            await backend.upsert_vectors(
                index_name=staging,
                vectors=[{**row, vector_field: vector} for row, vector in zip(page_rows, vectors)],
                metadata=None,
            )
            rows += len(page_rows)

    await drop(logical)
    await create(logical)
    from .sync import _ensure_filter_indexes, _ensure_fts_index

    await _ensure_fts_index(backend, logical, model_cls)
    copied = 0
    async for page_rows in _scan(backend, staging, [*scan_fields, vector_field], page_size):
        await backend.upsert_vectors(index_name=logical, vectors=page_rows, metadata=None)
        copied += len(page_rows)
    if _model_has_fts(model_cls):
        await backend.optimize_index(logical)
    # Built after the copy, the filter indexes cover every row without a compaction.
    await _ensure_filter_indexes(backend, logical, model_cls)
    await drop(staging)
    forget_query_compatibility(backend, logical)
    return RebuildResult(copied if resumed else rows, resumed)


async def _scan(
    backend: Any, index_name: str, fields: List[str], page_size: int
) -> AsyncIterator[List[Dict[str, Any]]]:
    """Yield the rows of one index page by page, from one snapshot."""

    cursor: Optional[str] = None
    snapshot: Optional[str] = None
    while True:
        page = await backend.scan_rows(
            index_name,
            filters={},
            fields=fields,
            page_size=page_size,
            cursor=cursor,
            snapshot=snapshot,
        )
        if page.items:
            yield [dict(row) for row in page.items]
        if page.next_cursor is None:
            return
        cursor, snapshot = page.next_cursor, page.snapshot
