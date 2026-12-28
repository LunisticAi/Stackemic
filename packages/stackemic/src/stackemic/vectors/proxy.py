"""Vectors Proxy - Context-bound backend access.

Provides a lightweight, context-aware proxy for per-request vector backend usage.
Storage-agnostic - the backend can be any VectorBackend implementation.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import TYPE_CHECKING, Any, Iterator, Optional

if TYPE_CHECKING:
    from .query import VectorQuery
    from .sync import VectorSync


_CURRENT_VECTORS: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "stackemic_vectors", default=None
)

_UNBOUND_MESSAGE = "No Vectors backend bound. Use Vectors.bind(backend) or Vectors.use(backend)."


class _UnboundVectorBackend:
    """Backend sentinel that keeps public introspection safe while unbound."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(_UNBOUND_MESSAGE)


class _VectorsProxy:
    """
    Lightweight, context-aware Vectors proxy.

    - Vectors.bind(obj): set the current backing backend
    - Vectors.use(obj): context manager to bind for a scope
    - Vectors.get(): return current backend or None
    - Vectors.clear(): remove current binding
    - Vectors.require_bound(): return bound backend or raise

    Any attribute access is forwarded to the bound object.
    """

    def bind(self, obj: Any) -> None:
        """Bind a backend object to the current context."""
        _CURRENT_VECTORS.set(obj)

    def require_bound(self) -> Any:
        """
        Return the currently bound backend or raise if none is bound.
        Useful for early validation in code paths that require a backend.
        """
        backend = _CURRENT_VECTORS.get()
        if backend is None:
            raise RuntimeError(_UNBOUND_MESSAGE)
        return backend

    @contextlib.contextmanager
    def use(self, obj: Any) -> Iterator[None]:
        """Context manager to bind a backend for a scope."""
        token = _CURRENT_VECTORS.set(obj)
        try:
            yield
        finally:
            try:
                _CURRENT_VECTORS.reset(token)
            except Exception:
                _CURRENT_VECTORS.set(None)

    def get(self, *args: Any, **kwargs: Any) -> Optional[Any]:
        """
        Dual-mode getter:

        - ``Vectors.get()`` returns the currently bound backend (or None).
        - ``Vectors.get(*args, **kwargs)`` delegates to the bound backend's
          own ``get(...)`` method (if the backend supports it).
        """
        target = _CURRENT_VECTORS.get()
        if not args and not kwargs:
            return target

        if target is None:
            raise RuntimeError(_UNBOUND_MESSAGE)

        method = getattr(target, "get", None)
        if not callable(method):
            raise AttributeError("Bound backend object has no callable get() method.")
        return method(*args, **kwargs)

    def clear(self) -> None:
        """Remove current binding."""
        _CURRENT_VECTORS.set(None)

    # ------------------------------------------------------------------
    # Convenience properties
    # ------------------------------------------------------------------

    @property
    def query(self) -> type["VectorQuery"]:
        """Access the VectorQuery builder class.

        Usage::

            results = Vectors.query.from_model(MyModel).semantic(...).all()
        """
        from .query import VectorQuery

        return VectorQuery

    def __call__(self, model_cls: Any, *, index: Optional[str] = None) -> "VectorQuery":
        """Create a query bound to a VectorModel class or to an embedded index of a SQL model."""
        from .query import VectorQuery

        return VectorQuery.from_model(_vector_model(model_cls, index))

    @property
    def sync(self) -> "VectorSync":
        """Create a VectorSync instance bound to the current backend.

        Usage::

            await Vectors.sync.ensure_schema(MyModel)
            count = await Vectors.sync.upsert("my_index", vectors=[...])

        Raises:
            RuntimeError: If a sync operation is attempted with no backend bound.
        """
        from stackemic.embeddings.proxy import Embeddings

        from .sync import VectorSync

        return VectorSync(_CURRENT_VECTORS.get() or _UnboundVectorBackend(), Embeddings.get())

    def resource(self, model_cls: Any, *, index: Optional[str] = None) -> Any:
        """Bind a request-scoped resource facade to a VectorModel class or embedded index."""
        from stackemic.embeddings.proxy import Embeddings

        from .query import VectorResource

        return VectorResource(
            model_cls=_vector_model(model_cls, index),
            backend=_CURRENT_VECTORS.get(),
            embeddings=Embeddings.get(),
        )

    async def add(self, instance: Any) -> int:
        """Insert or update one VectorModel instance using the bound backend."""
        return await self.sync.add(instance)

    async def add_all(self, instances: Any) -> int:
        """Insert or update VectorModel instances using the bound backend."""
        return await self.sync.add_all(instances)

    async def delete(self, target: Any, ids: Any = None, *, index: Optional[str] = None) -> int:
        """Delete vector rows by model instance, model class, or index name."""
        return await self.sync.delete(_vector_model(target, index), ids=ids)

    async def optimize(
        self,
        model_cls: Any,
        *,
        index: Optional[str] = None,
        cleanup_older_than: Any = None,
    ) -> None:
        """Compact the index of a model class through the bound backend."""
        await self.sync.optimize(
            _vector_model(model_cls, index), cleanup_older_than=cleanup_older_than
        )

    async def reconcile(
        self,
        model_cls: Any,
        *,
        scope: dict[str, Any],
        revision: str,
        rows: Any,
        index: Optional[str] = None,
    ) -> Any:
        """Replace one revisioned resource scope through the bound backend."""
        return await self.sync.reconcile(
            _vector_model(model_cls, index),
            scope=scope,
            revision=revision,
            rows=rows,
        )

    async def rebuild(
        self, model_cls: Any, *, index: Optional[str] = None, page_size: int = 500
    ) -> Any:
        """Re-embed the index of a model after its embedding identity changed.

        The rebuild is crash safe and resumes from a complete staging copy. Queries of the
        index raise `VectorRebuildRequiredError` until it finishes.
        """
        from .rebuild import rebuild_index

        return await rebuild_index(self.sync, _vector_model(model_cls, index), page_size=page_size)

    async def backfill(
        self, model_cls: Any, *, index: Optional[str] = None, page_size: int = 500
    ) -> Any:
        """Make the embedded index of an SQL model equal to its rows.

        Rows whose text hash is unchanged are not embedded again, and vectors without a row
        are removed. It repairs writes that did not go through the Stackemic `Session`.
        """
        from .embedded_sync import backfill

        return await backfill(model_cls, index=index, page_size=page_size)

    def __getattr__(self, name: str) -> Any:
        """Forward attribute access to the bound backend."""
        target = _CURRENT_VECTORS.get()
        if target is None:
            raise RuntimeError(_UNBOUND_MESSAGE)
        return getattr(target, name)


def _vector_model(model_cls: Any, index: Optional[str]) -> Any:
    """Map an SQL model with Embedded columns to its generated vector model."""

    from .embedded_models import is_sql_model_with_embedded_columns, resolve_embedded_model

    if is_sql_model_with_embedded_columns(model_cls):
        return resolve_embedded_model(model_cls, index)
    if index is not None:
        raise TypeError("index= selects an embedded index of an SQL model")
    return model_cls


Vectors = _VectorsProxy()


__all__ = [
    "Vectors",
    "_CURRENT_VECTORS",
]
