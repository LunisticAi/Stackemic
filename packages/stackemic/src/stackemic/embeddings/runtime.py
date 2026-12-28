"""Per-application embedding runtime: roles, cache, batching, lanes, and statistics.

The runtime runs its schedulers on one event loop in its own thread. Callers on any event loop
or thread reach it through `embed()` or `embed_sync()`, so batches of one embedder never
overlap and the query lane is shared by every caller.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Deque, Mapping, Sequence, TypeVar, cast

from stackemic._threads import isolated_thread

from .cache import CacheKey, EmbeddingCache, MemoryEmbeddingCache
from .errors import EmbeddingError
from .execution import ProcessExecution
from .identity import EmbeddingIdentity
from .process import ProcessSlot
from .protocol import Embedder, EmbeddingBatch, EmbeddingRole
from .stats import EmbeddingCounters, EmbeddingStats

_ROLES: tuple[EmbeddingRole, ...] = ("query", "document")
_T = TypeVar("_T")
_Call = Callable[[int, str, tuple[Any, ...]], "Future[Any]"]
_LOGGER = logging.getLogger(__name__)


@dataclass
class _Chunk:
    texts: list[str]
    future: asyncio.Future[tuple[EmbeddingBatch, float]]


@dataclass(eq=False)
class _Worker:
    """One worker of a scheduler: a thread worker (no slot) or one process slot.

    `warm` is the pending warm-up of the worker. A worker with a pending warm-up takes no chunk.
    """

    roles: tuple[EmbeddingRole, ...]
    slot: ProcessSlot | None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    chunk: _Chunk | None = None
    warm: asyncio.Future[None] | None = None
    stopping: bool = False
    thread_loaded: bool = False

    @property
    def query_only(self) -> bool:
        return self.roles == ("query",)

    @property
    def started(self) -> bool:
        return self.slot is None or self.slot.started

    @property
    def loaded(self) -> bool:
        return self.thread_loaded if self.slot is None else self.slot.loaded

    @property
    def idle(self) -> bool:
        return self.chunk is None and self.warm is None and not self.stopping


class _Scheduler:
    """Two lanes (query first, then document) dispatched to one or more workers.

    The scheduler gives each chunk to one idle worker that accepts its role:

    1. a started worker; a query prefers a query-only worker;
    2. for a query, no cold worker while a query-only worker is started or any worker warms:
       the query waits for it;
    3. a cold worker, which starts its process; a query prefers a query-only worker.

    Query-only workers never stop when idle. The other workers stop after `idle_stop_seconds`.
    A warm-up loads the model of the query workers (`_query_workers`) outside the lanes and
    the cache.
    """

    def __init__(self, name: str, embedder: Embedder, counters: EmbeddingCounters) -> None:
        self._name = name
        self._embedder = embedder
        self._counters = counters
        self._lanes: dict[EmbeddingRole, Deque[_Chunk]] = {role: deque() for role in _ROLES}
        self._workers: list[_Worker] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._idle_seconds: float | None = None
        self._plan: list[tuple[tuple[EmbeddingRole, ...], ProcessSlot | None]] = [(_ROLES, None)]
        execution = embedder.execution
        if isinstance(execution, ProcessExecution):
            spec = embedder.spec()
            self._idle_seconds = execution.idle_stop_seconds
            self._plan = [
                (
                    ("query",) if index < execution.query_workers else _ROLES,
                    ProcessSlot(spec, execution.memory_limit_mb),
                )
                for index in range(execution.workers)
            ]

    @property
    def slots(self) -> list[ProcessSlot]:
        return [slot for _, slot in self._plan if slot is not None]

    @property
    def query_ready(self) -> bool:
        """True when every query worker has loaded the model."""

        workers = self._query_workers()
        return bool(workers) and all(worker.loaded for worker in workers)

    def _ensure_workers(self) -> None:
        if not self._tasks:
            loop = asyncio.get_running_loop()
            self._workers = [_Worker(roles, slot) for roles, slot in self._plan]
            self._tasks = [loop.create_task(self._work(worker)) for worker in self._workers]

    def _query_workers(self) -> list[_Worker]:
        """The workers that a query goes to first: the query-only workers, else the first one."""

        query_only = [worker for worker in self._workers if worker.query_only]
        return query_only or self._workers[:1]

    async def submit(self, role: EmbeddingRole, texts: list[str]) -> _Chunk:
        """Queue one chunk. Runs on the runtime loop only."""

        self._ensure_workers()
        chunk = _Chunk(texts, asyncio.get_running_loop().create_future())
        self._lanes[role].append(chunk)
        self._dispatch()
        return chunk

    async def warm(self) -> None:
        """Load the model of every query worker. Runs on the runtime loop only.

        A loaded worker is not loaded again, and a warm-up that already runs is joined.
        """

        self._ensure_workers()
        pending = [self._schedule_warm(worker) for worker in self._query_workers()]
        await asyncio.gather(*(asyncio.shield(future) for future in pending if future is not None))

    def _schedule_warm(self, worker: _Worker) -> asyncio.Future[None] | None:
        """Give the worker a warm-up; None when its model is loaded and no warm-up runs."""

        if worker.warm is None and not worker.loaded:
            future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            future.add_done_callback(_retrieve)
            worker.warm = future
            worker.wake.set()
        return worker.warm

    def _dispatch(self) -> None:
        for role in _ROLES:
            lane = self._lanes[role]
            while lane:
                if lane[0].future.done():
                    lane.popleft()
                    continue
                worker = self._select(role)
                if worker is None:
                    break
                worker.chunk = lane.popleft()
                worker.wake.set()

    def _select(self, role: EmbeddingRole) -> _Worker | None:
        idle = [worker for worker in self._workers if worker.idle and role in worker.roles]
        started = [worker for worker in idle if worker.started]
        if started:
            return self._prefer(started, role)
        if role == "query" and any(
            worker.warm is not None or (worker.query_only and worker.started)
            for worker in self._workers
        ):
            return None
        return self._prefer(idle, role)

    @staticmethod
    def _prefer(workers: list[_Worker], role: EmbeddingRole) -> _Worker | None:
        if not workers:
            return None
        if role == "query":
            return min(workers, key=lambda worker: not worker.query_only)
        return workers[0]

    async def _work(self, worker: _Worker) -> None:
        slot = worker.slot
        while True:
            while worker.chunk is None and worker.warm is None:
                worker.wake.clear()
                timeout = (
                    self._idle_seconds
                    if slot is not None and slot.started and not worker.query_only
                    else None
                )
                try:
                    async with asyncio.timeout(timeout):
                        await worker.wake.wait()
                except TimeoutError:
                    if worker.chunk is None and worker.warm is None and slot is not None:
                        worker.stopping = True
                        try:
                            await slot.shutdown()
                        finally:
                            worker.stopping = False
                        self._dispatch()
            if worker.warm is not None:
                await self._load(worker, worker.warm)
            else:
                chunk = worker.chunk
                try:
                    if chunk is not None and not chunk.future.done():
                        await self._run(worker, chunk)
                finally:
                    worker.chunk = None
            self._dispatch()

    async def _load(self, worker: _Worker, future: asyncio.Future[None]) -> None:
        started = time.perf_counter()
        try:
            if not worker.loaded:
                if worker.slot is None:
                    await asyncio.to_thread(self._embedder.load)
                    worker.thread_loaded = True
                else:
                    await worker.slot.load()
                self._counters.warm_ups += 1
                self._counters.warm_up_seconds = time.perf_counter() - started
        except asyncio.CancelledError:
            _settle_exception(future, _stopped())
            raise
        except Exception as exc:
            self._counters.errors += 1
            _settle_exception(future, self._error(exc))
        else:
            if not future.done():
                future.set_result(None)
        finally:
            worker.warm = None

    async def _run(self, worker: _Worker, chunk: _Chunk) -> None:
        started = time.perf_counter()
        try:
            if worker.slot is None:
                batch = await asyncio.to_thread(self._embedder.embed, chunk.texts)
                worker.thread_loaded = True
            else:
                batch, restarted = await worker.slot.run(chunk.texts)
                if restarted and worker.query_only:
                    self._schedule_warm(worker)
        except asyncio.CancelledError:
            _settle_exception(chunk.future, _stopped())
            raise
        except Exception as exc:
            _settle_exception(chunk.future, self._error(exc))
        else:
            if not chunk.future.done():
                chunk.future.set_result((batch, time.perf_counter() - started))

    def _error(self, exc: Exception) -> EmbeddingError:
        if isinstance(exc, EmbeddingError):
            return exc
        error = EmbeddingError(f"Embedding {self._name!r} failed: {exc}", code="embedding_failed")
        error.__cause__ = exc
        return error

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        workers, self._workers = self._workers, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        stopped: list[asyncio.Future[Any]] = []
        for worker in workers:
            if worker.chunk is not None:
                stopped.append(worker.chunk.future)
            if worker.warm is not None:
                stopped.append(worker.warm)
        for lane in self._lanes.values():
            stopped.extend(chunk.future for chunk in lane)
            lane.clear()
        for future in stopped:
            _settle_exception(future, _stopped())
        for slot in self.slots:
            await slot.shutdown()


def _stopped() -> EmbeddingError:
    return EmbeddingError("Embedding runtime stopped", code="embedding_failed")


def _settle_exception(future: asyncio.Future[Any], error: BaseException) -> None:
    if not future.done():
        future.set_exception(error)


def _retrieve(future: asyncio.Future[Any]) -> None:
    """Mark the error of a warm-up as seen: a background warm-up has no caller."""

    if not future.cancelled():
        future.exception()


def _vector_key(fingerprint: str, role: str, text: str) -> CacheKey:
    return fingerprint, role, hashlib.sha256(text.encode()).hexdigest()


class EmbeddingRuntime:
    """Owns every registered embedder of one application.

    Application code reaches it through the `Embeddings` proxy and through `Vectors`.
    """

    def __init__(
        self,
        embedders: Mapping[str, Embedder],
        *,
        cache: EmbeddingCache | None = None,
        instrumentor_resolver: Callable[[], Any] | None = None,
    ) -> None:
        if cache is not None and not isinstance(cache, EmbeddingCache):
            raise TypeError(
                "EmbeddingRuntime cache must implement stackemic.embeddings.EmbeddingCache"
            )
        self._embedders: dict[str, Embedder] = dict(embedders)
        self._cache: EmbeddingCache = MemoryEmbeddingCache() if cache is None else cache
        self._instrumentor_resolver = instrumentor_resolver
        self._counters = {name: EmbeddingCounters() for name in self._embedders}
        self._schedulers = {
            name: _Scheduler(name, embedder, self._counters[name])
            for name, embedder in self._embedders.items()
        }
        self._open = False
        self._loop_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._inflight: set[asyncio.Task[Any]] = set()
        # In a worker: (call, cancel) of the runtime of the main process.
        self._delegate: tuple[_Call, Callable[[int], None]] | None = None
        self._tokens = itertools.count(1)

    def delegate_to(self, call: _Call, cancel: Callable[[int], None]) -> None:
        """In a worker, ask the main process, which holds the models.

        ``identity`` and ``names`` stay local.
        """

        self._delegate = (call, cancel)

    async def _ask(self, operation: str, *args: Any) -> Any:
        assert self._delegate is not None
        call, cancel = self._delegate
        token = next(self._tokens)
        try:
            return await asyncio.wrap_future(call(token, operation, args))
        except asyncio.CancelledError:
            cancel(token)
            raise

    def _ask_sync(self, operation: str, *args: Any) -> Any:
        assert self._delegate is not None
        return self._delegate[0](next(self._tokens), operation, args).result()

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._embedders)

    @property
    def cache(self) -> EmbeddingCache:
        return self._cache

    @property
    def running(self) -> bool:
        """True between `start()` and `stop()`."""

        return self._open

    def identity(self, name: str) -> EmbeddingIdentity:
        return self._embedder(name).identity

    def stats(self) -> EmbeddingStats:
        if self._delegate is not None:
            return cast(EmbeddingStats, self._ask_sync("stats"))
        return EmbeddingStats({name: replace(c) for name, c in self._counters.items()})

    def query_ready(self, name: str) -> bool:
        """True when the query workers of embedder `name` have loaded the model.

        It is False before the first warm-up or query, and after a query worker stops.
        """

        self._embedder(name)
        if self._delegate is not None:
            return bool(self._ask_sync("query_ready", name))
        return self._schedulers[name].query_ready

    async def start(self) -> None:
        """Start the runtime loop thread.

        Models load on first use, on `warm()`, or in the background now for each embedder whose
        execution sets `warm_on_start`.
        """

        self._open = True
        if self._delegate is not None:
            return
        loop = self._ensure_loop()
        names = [
            name for name, embedder in self._embedders.items() if embedder.execution.warm_on_start
        ]
        if names:
            asyncio.run_coroutine_threadsafe(self._tracked(self._warm_in_background(names)), loop)

    async def warm(self, name: str | None = None) -> None:
        """Load the model of the query workers of `name`, or of every embedder.

        It returns when those workers are ready. A loaded worker is not loaded again, and a
        warm-up that already runs is joined. The query workers are the query-only workers of a
        `ProcessExecution`, else the first worker. A failure raises `EmbeddingError`; the next
        warm-up or query tries again. Callable from any event loop.
        """

        names = self._warm_names(name)
        if self._delegate is not None:
            await self._ask("warm", name)
            return
        await self._call(lambda: self._warm_on_loop(names))

    def warm_sync(self, name: str | None = None) -> None:
        """Blocking form of `warm()` for synchronous code; it blocks the calling thread."""

        names = self._warm_names(name)
        if self._delegate is not None:
            self._ask_sync("warm", name)
            return
        self._call_sync("warm_sync", lambda: self._warm_on_loop(names))

    async def stop(self) -> None:
        """Fail pending work, stop every worker, close the cache, and end the loop thread."""

        self._open = False
        with self._loop_lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is not None and thread is not None:
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._shutdown(), loop))
            loop.call_soon_threadsafe(loop.stop)
            await asyncio.to_thread(thread.join)
            loop.close()
        self._cache.close()

    async def embed(
        self, name: str, texts: Sequence[str], *, role: EmbeddingRole
    ) -> list[list[float]]:
        """Return one vector per text, in input order. Callable from any event loop."""

        batch = self._prepare(name, texts, role)
        if not batch:
            return []
        if self._delegate is not None:
            return cast("list[list[float]]", await self._ask("embed", name, batch, role))
        return await self._call(lambda: self._embed_on_loop(name, batch, role))

    def embed_sync(
        self, name: str, texts: Sequence[str], *, role: EmbeddingRole
    ) -> list[list[float]]:
        """Blocking form of `embed()` for synchronous code; it blocks the calling thread."""

        batch = self._prepare(name, texts, role)
        if not batch:
            return []
        if self._delegate is not None:
            return cast("list[list[float]]", self._ask_sync("embed", name, batch, role))
        return self._call_sync("embed_sync", lambda: self._embed_on_loop(name, batch, role))

    async def _call(self, work: Callable[[], Awaitable[_T]]) -> _T:
        """Run `work` on the runtime loop and await it from the calling loop."""

        loop = self._ensure_loop()
        if asyncio.get_running_loop() is loop:
            return await self._tracked(work())
        future = asyncio.run_coroutine_threadsafe(self._tracked(work()), loop)
        try:
            return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            future.cancel()
            raise

    def _call_sync(self, method: str, work: Callable[[], Awaitable[_T]]) -> _T:
        loop = self._ensure_loop()
        if threading.current_thread() is self._thread:
            raise RuntimeError(f"{method}() cannot run on the embedding runtime thread")
        return asyncio.run_coroutine_threadsafe(self._tracked(work()), loop).result()

    def _warm_names(self, name: str | None) -> list[str]:
        if name is None:
            return list(self._embedders)
        self._embedder(name)
        return [name]

    async def _warm_on_loop(self, names: list[str]) -> None:
        await asyncio.gather(*(self._schedulers[name].warm() for name in names))

    async def _warm_in_background(self, names: list[str]) -> None:
        try:
            await self._warm_on_loop(names)
        except Exception as exc:  # noqa: BLE001 - warm() and the next query report the error
            _LOGGER.warning("Embedding warm-up at start failed: %s", exc)

    def _prepare(self, name: str, texts: Sequence[str], role: EmbeddingRole) -> list[str]:
        self._embedder(name)
        if role not in _ROLES:
            raise ValueError(f"Embedding role must be 'query' or 'document', got {role!r}")
        if isinstance(texts, str):
            raise TypeError("embed() takes a sequence of texts, not one string")
        return list(texts)

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._loop_lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                ready = threading.Event()

                def run() -> None:
                    asyncio.set_event_loop(loop)
                    loop.call_soon(ready.set)
                    loop.run_forever()

                thread = isolated_thread(run, name="stackemic-embeddings")
                thread.start()
                ready.wait()
                self._loop, self._thread = loop, thread
            return self._loop

    async def _shutdown(self) -> None:
        for scheduler in self._schedulers.values():
            await scheduler.stop()
        current = asyncio.current_task()
        pending = [task for task in self._inflight if task is not current]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _tracked(self, work: Awaitable[_T]) -> _T:
        """Await `work` on the runtime loop; `stop()` waits for it."""

        task = asyncio.current_task()
        if task is not None:
            self._inflight.add(task)
        try:
            return await work
        finally:
            if task is not None:
                self._inflight.discard(task)

    async def _cache_get(self, keys: list[CacheKey]) -> dict[CacheKey, tuple[float, ...]]:
        if isinstance(self._cache, MemoryEmbeddingCache):
            return self._cache.get_many(keys)
        return await asyncio.to_thread(self._cache.get_many, keys)

    async def _cache_put(self, items: dict[CacheKey, tuple[float, ...]]) -> None:
        if isinstance(self._cache, MemoryEmbeddingCache):
            self._cache.put_many(items)
        else:
            await asyncio.to_thread(self._cache.put_many, items)

    async def _embed_on_loop(
        self, name: str, texts: list[str], role: EmbeddingRole
    ) -> list[list[float]]:
        embedder = self._embedder(name)
        identity = embedder.identity
        counters = self._counters[name]
        counters.calls += 1
        counters.texts += len(texts)

        keys = [_vector_key(identity.fingerprint, role, text) for text in texts]
        cached = await self._cache_get(keys)
        results: list[tuple[float, ...] | None] = [cached.get(key) for key in keys]
        misses: dict[str, list[int]] = {}
        for index, (text, vector) in enumerate(zip(texts, results)):
            if vector is None:
                misses.setdefault(text, []).append(index)
        hits = len(texts) - sum(len(indexes) for indexes in misses.values())
        counters.cache_hits += hits
        self._record(
            "record_embedding_cache",
            embedding=name,
            role=role,
            hits=hits,
            misses=len(texts) - hits,
        )

        if misses:
            await self._embed_misses(name, embedder, role, misses, results)
        if any(vector is None for vector in results):
            raise EmbeddingError(
                f"Embedding {name!r} left texts without a vector", code="embedding_result_mismatch"
            )
        return [list(vector) for vector in results if vector is not None]

    async def _embed_misses(
        self,
        name: str,
        embedder: Embedder,
        role: EmbeddingRole,
        misses: dict[str, list[int]],
        results: list[tuple[float, ...] | None],
    ) -> None:
        identity = embedder.identity
        prefix = identity.query_prefix if role == "query" else identity.document_prefix
        unique = sorted(misses, key=lambda text: len(prefix) + len(text), reverse=True)
        size = embedder.batch_size
        groups = [unique[start : start + size] for start in range(0, len(unique), size)]
        scheduler = self._schedulers[name]
        chunks = [
            await scheduler.submit(role, [prefix + text for text in group]) for group in groups
        ]
        counters = self._counters[name]
        try:
            for group, chunk in zip(groups, chunks):
                try:
                    batch, seconds = await chunk.future
                    self._check(name, identity, batch, len(group))
                except Exception:
                    counters.errors += 1
                    raise
                counters.batches += 1
                counters.seconds += seconds
                counters.tokens += batch.token_count or 0
                self._record(
                    "record_embedding_batch",
                    embedding=name,
                    role=role,
                    texts=len(group),
                    tokens=batch.token_count,
                    seconds=seconds,
                )
                stored_items: dict[CacheKey, tuple[float, ...]] = {}
                for text, vector in zip(group, batch.vectors):
                    stored = tuple(float(value) for value in vector)
                    stored_items[_vector_key(identity.fingerprint, role, text)] = stored
                    for index in misses[text]:
                        results[index] = stored
                await self._cache_put(stored_items)
        finally:
            for chunk in chunks:
                if not chunk.future.done():
                    chunk.future.cancel()

    @staticmethod
    def _check(name: str, identity: EmbeddingIdentity, batch: EmbeddingBatch, count: int) -> None:
        if len(batch.vectors) != count:
            raise EmbeddingError(
                f"Embedding {name!r} returned {len(batch.vectors)} vectors for {count} texts",
                code="embedding_result_mismatch",
            )
        for vector in batch.vectors:
            if len(vector) != identity.dimensions:
                raise EmbeddingError(
                    f"Embedding {name!r} returned {len(vector)} dimensions; "
                    f"expected {identity.dimensions}",
                    code="embedding_result_mismatch",
                )

    def _embedder(self, name: str) -> Embedder:
        embedder = self._embedders.get(name)
        if embedder is None:
            raise EmbeddingError(
                f"Embedding {name!r} is not configured. "
                "Pass it through Stackemic(..., embeddings={...}).",
                code="embedding_not_configured",
            )
        return embedder

    def _record(self, method: str, **fields: Any) -> None:
        if self._instrumentor_resolver is None:
            return
        try:
            record = getattr(self._instrumentor_resolver(), method, None)
            if callable(record):
                record(**fields)
        except Exception:  # noqa: BLE001 - metrics never break embedding
            pass


__all__ = ["EmbeddingRuntime"]
