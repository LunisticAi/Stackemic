from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from stackemic import DELETE, GET, POST
from stackemic.vectors import (
    VectorError,
    VectorIndexNotFoundError,
    VectorModel,
)
from stackemic.vectors.model import find_vector_model
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.sync import _vector_tenant_key


class VectorEndpoints:
    """Mixin providing vector search, reindex, and delete-index endpoints.

    Combine with a ``VectorModel`` subclass::

        class DocumentChunk(VectorEndpoints, VectorModel):
            __tablename__ = "doc_chunks"
            vector: Vector[384]
    """

    if TYPE_CHECKING:
        vectors: Any

    @GET("search")
    async def search(
        self,
        query_vector: List[float],
        top_k: int = 10,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Search the vector index using a query vector.

        Args:
            query_vector: Query embedding vector.
            top_k: Maximum number of results (default 10).
            filters: Optional equality metadata filters.

        Returns:
            List of result dicts with ``id``, ``score``, and metadata fields.
        """
        model_cls = _resolve_vector_model(self)
        q = VectorQuery.from_model(model_cls).semantic(query_vector)
        if filters:
            q = q.where(filters)
        return await q.limit(top_k).rows()

    @POST("reindex", permissions=["admin"])
    async def reindex(self) -> Dict[str, str]:
        """Drop and recreate the vector index for this model."""
        model_cls = _resolve_vector_model(self)
        await self.vectors.sync.reindex(model_cls)
        return {"status": "ok", "message": f"Reindexed {model_cls.__name__}"}

    @DELETE("index", permissions=["admin"])
    async def delete_index(self) -> Dict[str, str]:
        """Delete the vector index for this model."""
        model_cls = _resolve_vector_model(self)
        if _vector_tenant_key(model_cls) is not None:
            raise VectorError(
                f"{model_cls.__name__} is tenant scoped; its index cannot be deleted through an endpoint"
            )
        index_name = model_cls.resolve_tablename()
        backend = self.vectors.require_bound()
        try:
            await backend.delete_index(index_name)
        except VectorIndexNotFoundError:
            pass
        return {"status": "ok", "message": f"Deleted index {index_name}"}


def _resolve_vector_model(ctx: Any) -> type[VectorModel]:
    """Return the vector model that owns the current endpoint."""
    route = ctx.route_spec
    owner = str(getattr(route, "owner_class", None) or route.owner)
    model = find_vector_model(
        owner,
        qualified_name=str(getattr(route, "owner_qualified_name", "") or ""),
        handler=route.handler,
    )
    if model is None:
        raise RuntimeError(
            f"Cannot resolve VectorModel subclass for owner '{owner}'. "
            f"Ensure the model class is importable and inherits from VectorModel."
        )
    return model


__all__ = [
    "VectorEndpoints",
]
