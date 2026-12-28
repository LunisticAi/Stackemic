"""Worker-process side of `ProcessExecution`."""

from __future__ import annotations

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Callable, Sequence, TypeVar

from .errors import EmbeddingError
from .protocol import Embedder, EmbedderSpec, EmbeddingBatch, build_embedder

_T = TypeVar("_T")
_SPEC: EmbedderSpec | None = None
_EMBEDDER: Embedder | None = None


def init_worker(spec: EmbedderSpec) -> None:
    """Keep the spec in the worker process.

    The first call builds the embedder, so a provider error reaches the caller with its code
    instead of breaking the process pool.
    """

    global _SPEC
    _SPEC = spec


def _embedder() -> Embedder:
    global _EMBEDDER
    if _EMBEDDER is None:
        if _SPEC is None:
            raise EmbeddingError(
                "Embedding worker is not initialised", code="embedding_worker_failed"
            )
        _EMBEDDER = build_embedder(_SPEC)
    return _EMBEDDER


def load_model() -> None:
    """Build the embedder of the worker and load its model."""

    _embedder().load()


def run_batch(texts: Sequence[str]) -> tuple[EmbeddingBatch, int]:
    """Embed one chunk in the worker and report the resident memory of the process."""

    import psutil

    batch = _embedder().embed(list(texts))
    return batch, psutil.Process().memory_info().rss


class ProcessSlot:
    """One worker process, started by its first load or chunk."""

    def __init__(self, spec: EmbedderSpec, memory_limit_mb: int | None) -> None:
        self._spec = spec
        self._memory_limit_bytes = (
            None if memory_limit_mb is None else memory_limit_mb * 1024 * 1024
        )
        self._executor: ProcessPoolExecutor | None = None
        self._loaded = False

    @property
    def started(self) -> bool:
        return self._executor is not None

    @property
    def loaded(self) -> bool:
        """True while the process runs and its embedder has loaded the model."""

        return self._executor is not None and self._loaded

    async def load(self) -> None:
        """Start the process if needed, then build the embedder and load the model.

        A failure stops the process, so the next load or chunk starts a new one.
        """

        try:
            await self._call(load_model)
        except Exception:
            await self.shutdown()
            raise
        self._loaded = True

    async def run(self, texts: Sequence[str]) -> tuple[EmbeddingBatch, bool]:
        """Embed one chunk. The flag is True when the memory limit stopped the process."""

        batch, rss = await self._call(run_batch, list(texts))
        self._loaded = True
        if self._memory_limit_bytes is not None and rss > self._memory_limit_bytes:
            await self.shutdown()
            return batch, True
        return batch, False

    async def _call(self, function: Callable[..., _T], *args: Any) -> _T:
        if self._executor is None:
            self._executor = ProcessPoolExecutor(
                max_workers=1,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=init_worker,
                initargs=(self._spec,),
            )
        executor = self._executor
        try:
            return await asyncio.get_running_loop().run_in_executor(executor, function, *args)
        except BrokenProcessPool as exc:
            await self.shutdown()
            raise EmbeddingError(
                "Embedding worker process stopped unexpectedly", code="embedding_worker_failed"
            ) from exc

    async def shutdown(self) -> None:
        executor, self._executor = self._executor, None
        self._loaded = False
        if executor is not None:
            await asyncio.to_thread(executor.shutdown, True)
