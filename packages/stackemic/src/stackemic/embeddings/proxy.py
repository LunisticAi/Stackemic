"""Embeddings proxy: context-bound access to the application embedding runtime."""

from __future__ import annotations

import contextlib
import contextvars
from typing import TYPE_CHECKING, Any, Iterator, Optional, Sequence

if TYPE_CHECKING:
    from .identity import EmbeddingIdentity
    from .runtime import EmbeddingRuntime

_CURRENT_EMBEDDINGS: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "stackemic_embeddings", default=None
)

_UNBOUND_MESSAGE = (
    "No Embeddings runtime bound. Use Embeddings.bind(runtime) or Embeddings.use(runtime), "
    "or call it inside a Stackemic endpoint or job."
)


class EmbeddingClient:
    """One named embedding of the bound runtime."""

    def __init__(self, runtime: "EmbeddingRuntime", name: str) -> None:
        self._runtime = runtime
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    @property
    def identity(self) -> "EmbeddingIdentity":
        return self._runtime.identity(self._name)

    async def query(self, text: str) -> list[float]:
        """Embed one search query."""

        return (await self._runtime.embed(self._name, [text], role="query"))[0]

    async def queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed several search queries."""

        return await self._runtime.embed(self._name, texts, role="query")

    async def documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed several documents for storage."""

        return await self._runtime.embed(self._name, texts, role="document")

    @property
    def sync(self) -> "SyncEmbeddingClient":
        """The same embedding for synchronous code; each call blocks the calling thread."""

        return SyncEmbeddingClient(self._runtime, self._name)


class SyncEmbeddingClient:
    """Blocking access to one named embedding, for synchronous endpoints and helpers."""

    def __init__(self, runtime: "EmbeddingRuntime", name: str) -> None:
        self._runtime = runtime
        self._name = name

    def query(self, text: str) -> list[float]:
        """Embed one search query."""

        return self._runtime.embed_sync(self._name, [text], role="query")[0]

    def queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed several search queries."""

        return self._runtime.embed_sync(self._name, texts, role="query")

    def documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed several documents for storage."""

        return self._runtime.embed_sync(self._name, texts, role="document")


class _EmbeddingsProxy:
    """Context-aware access to the embedding runtime.

    - `Embeddings.bind(runtime)` / `Embeddings.use(runtime)` / `Embeddings.get()`
    - `Embeddings("name")` returns an `EmbeddingClient`
    """

    def bind(self, runtime: Any) -> None:
        _CURRENT_EMBEDDINGS.set(runtime)

    def require_bound(self) -> Any:
        runtime = _CURRENT_EMBEDDINGS.get()
        if runtime is None:
            raise RuntimeError(_UNBOUND_MESSAGE)
        return runtime

    @contextlib.contextmanager
    def use(self, runtime: Any) -> Iterator[None]:
        token = _CURRENT_EMBEDDINGS.set(runtime)
        try:
            yield
        finally:
            try:
                _CURRENT_EMBEDDINGS.reset(token)
            except Exception:
                _CURRENT_EMBEDDINGS.set(None)

    def get(self) -> Optional[Any]:
        return _CURRENT_EMBEDDINGS.get()

    def clear(self) -> None:
        _CURRENT_EMBEDDINGS.set(None)

    def __call__(self, name: str) -> EmbeddingClient:
        return EmbeddingClient(self.require_bound(), name)


Embeddings = _EmbeddingsProxy()

__all__ = ["EmbeddingClient", "Embeddings", "SyncEmbeddingClient"]
