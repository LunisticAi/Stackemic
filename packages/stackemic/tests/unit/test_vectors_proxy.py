"""Exhaustive tests for stackemic.vectors.proxy.Vectors.

Covers:
- A1: Basic lifecycle (bind, get, use, clear, getattr forwarding, nested use)
- A2: Error propagation & restoration
- A3: Reentrancy / recursion
- A4: Explicit bind vs use
- A5: Thread isolation (sync)
- A6: Task isolation (async)
- A7: Proxy forwarding
- F:  Performance sanity (100 rapid calls)
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Dict, List, Literal, Optional
from unittest.mock import MagicMock

import pytest
from stackemic.embeddings import DeterministicEmbedder, EmbeddingRuntime, Embeddings
from stackemic.vectors.backend import VectorBackend, VectorIndexNotFoundError
from stackemic.vectors.model import Embed, Key, Revision, Scope, Vector, VectorModel
from stackemic.vectors.proxy import _CURRENT_VECTORS, Vectors
from stackemic.vectors.results import ScanPage

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FakeBackend:
    """Minimal fake backend for testing proxy forwarding."""

    def __init__(self, name: str = "default"):
        self.name = name
        self._vectors: list[list[float]] = []

    async def create_index(
        self,
        name: str,
        dimension: int,
        metric: str = "cosine",
        **config: Any,
    ) -> str:
        return f"created:{name}"

    async def get_index_info(self, name: str) -> Dict[str, Any]:
        raise VectorIndexNotFoundError(name)

    async def list_indexes(self) -> List[str]:
        return ["idx_a", "idx_b"]

    async def upsert_vectors(
        self,
        index_name: str,
        vectors: List[Any],
        metadata: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        self._vectors.extend(vectors)
        return len(vectors)

    async def delete_vectors(self, index_name: str, ids: List[str], *, filters: Any = None) -> int:
        return len(ids)

    def status(self) -> str:
        return f"backend:{self.name}"


@pytest.fixture(autouse=True)
def _bound_embeddings():
    with Embeddings.use(EmbeddingRuntime({"semantic": DeterministicEmbedder(dimensions=2)})):
        yield


class FakeVectorModel(VectorModel):
    __tablename__ = "fake_vector_models"

    id: Key[str]
    title: str
    vector: Vector[2]


class ReconciledVectorModel(VectorModel):
    __tablename__ = "reconciled_vector_models"

    id: Key[str]
    workspace_id: Scope[str]
    revision: Revision[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[2]


# ---------------------------------------------------------------------------
# A1: Basic lifecycle
# ---------------------------------------------------------------------------


class TestBasicLifecycle:
    """Vectors proxy basic operations."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_initial_state_is_none(self):
        assert Vectors.get() is None

    def test_bind_and_get(self):
        backend = FakeBackend()
        Vectors.bind(backend)
        assert Vectors.get() is backend

    def test_clear(self):
        Vectors.bind(FakeBackend())
        Vectors.clear()
        assert Vectors.get() is None

    def test_use_context_manager(self):
        backend = FakeBackend("scoped")
        with Vectors.use(backend):
            assert Vectors.get() is backend
            assert Vectors.get().name == "scoped"
        assert Vectors.get() is None

    def test_nested_use(self):
        outer = FakeBackend("outer")
        inner = FakeBackend("inner")

        with Vectors.use(outer):
            assert Vectors.get() is outer
            with Vectors.use(inner):
                assert Vectors.get() is inner
            assert Vectors.get() is outer
        assert Vectors.get() is None

    def test_getattr_forwarding(self):
        backend = FakeBackend()
        Vectors.bind(backend)
        result = Vectors.status()
        assert result == "backend:default"

    @pytest.mark.asyncio
    async def test_getattr_upsert_vectors(self):
        backend = FakeBackend()
        Vectors.bind(backend)
        await Vectors.upsert_vectors("idx", [[1.0, 2.0]])
        assert backend._vectors == [[1.0, 2.0]]

    @pytest.mark.asyncio
    async def test_add_model_instance_is_vector_session_api(self):
        backend = FakeBackend()
        Vectors.bind(backend)

        count = await Vectors.add(FakeVectorModel(id="a", title="A", vector=[1.0, 2.0]))

        assert count == 1
        assert backend._vectors == [{"id": "a", "title": "A", "vector": [1.0, 2.0]}]

    @pytest.mark.asyncio
    async def test_reconcile_replaces_one_scope_after_successful_upsert(self):
        backend = FakeBackend()

        async def scan_rows(index_name, *, filters, fields, page_size, cursor, snapshot):
            assert index_name == "reconciled_vector_models"
            assert filters == {"workspace_id": "ws-1"}
            return ScanPage(
                items=[
                    {"id": "keep", "workspace_id": "ws-1", "revision": "old"},
                    {"id": "stale", "workspace_id": "ws-1", "revision": "old"},
                ],
                next_cursor=None,
                snapshot="1",
            )

        backend.scan_rows = scan_rows
        deleted: list[str] = []

        async def delete_vectors(index_name, ids, *, filters=None):
            deleted.extend(ids)
            return len(ids)

        backend.delete_vectors = delete_vectors
        Vectors.bind(backend)

        result = await Vectors.reconcile(
            ReconciledVectorModel,
            scope={"workspace_id": "ws-1"},
            revision="new",
            rows=[
                ReconciledVectorModel(
                    id="keep",
                    workspace_id="ws-1",
                    revision="new",
                    text="kept",
                    vector=[1.0, 0.0],
                ),
                ReconciledVectorModel(
                    id="added",
                    workspace_id="ws-1",
                    revision="new",
                    text="added",
                    vector=[0.0, 1.0],
                ),
            ],
        )

        assert result.revision == "new"
        assert result.upserted == 2
        assert result.deleted == 1
        assert result.unchanged is False
        assert deleted == ["stale"]

    @pytest.mark.asyncio
    async def test_reconcile_never_deletes_old_rows_when_upsert_fails(self):
        backend = FakeBackend()

        async def scan_rows(index_name, *, filters, fields, page_size, cursor, snapshot):
            return ScanPage(
                items=[{"id": "old", "workspace_id": "ws-1", "revision": "old"}],
                next_cursor=None,
                snapshot="1",
            )

        async def failing_upsert(index_name, vectors, metadata=None):
            raise RuntimeError("write failed")

        backend.scan_rows = scan_rows
        backend.upsert_vectors = failing_upsert
        backend.delete_vectors = MagicMock()
        Vectors.bind(backend)

        with pytest.raises(RuntimeError, match="write failed"):
            await Vectors.reconcile(
                ReconciledVectorModel,
                scope={"workspace_id": "ws-1"},
                revision="new",
                rows=[
                    ReconciledVectorModel(
                        id="new",
                        workspace_id="ws-1",
                        revision="new",
                        text="new",
                        vector=[1.0, 0.0],
                    )
                ],
            )

        backend.delete_vectors.assert_not_called()

    def test_query_model_is_public_query_entrypoint(self):
        query = Vectors.query(FakeVectorModel)

        assert query._model_cls is FakeVectorModel

    def test_getattr_raises_when_unbound(self):
        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            Vectors.list_indexes()

    def test_require_bound_returns_backend(self):
        backend = FakeBackend()
        Vectors.bind(backend)
        assert Vectors.require_bound() is backend

    def test_require_bound_raises_when_unbound(self):
        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            Vectors.require_bound()


# ---------------------------------------------------------------------------
# A2: Error propagation & restoration
# ---------------------------------------------------------------------------


class TestErrorPropagation:
    """Vectors.use restores state after exceptions."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_exception_inside_use_restores_outer(self):
        outer = FakeBackend("outer")
        inner = FakeBackend("inner")

        with Vectors.use(outer):
            try:
                with Vectors.use(inner):
                    assert Vectors.get() is inner
                    raise ValueError("boom")
            except ValueError:
                pass
            # Outer backend restored after inner raises
            assert Vectors.get() is outer

    def test_exception_inside_use_clears_if_no_outer(self):
        backend = FakeBackend()
        try:
            with Vectors.use(backend):
                assert Vectors.get() is backend
                raise ValueError("boom")
        except ValueError:
            pass
        # No outer backend → back to None
        assert Vectors.get() is None

    def test_exception_does_not_leak_inner_backend(self):
        """Verify inner backend never leaks to outer scope."""
        inner = FakeBackend("inner")
        try:
            with Vectors.use(inner):
                raise RuntimeError("fail")
        except RuntimeError:
            pass
        assert Vectors.get() is None

    def test_deeply_nested_exception_restoration(self):
        """Three levels: exception at deepest restores all the way."""
        b1 = FakeBackend("b1")
        b2 = FakeBackend("b2")
        b3 = FakeBackend("b3")

        with Vectors.use(b1):
            with Vectors.use(b2):
                try:
                    with Vectors.use(b3):
                        assert Vectors.get() is b3
                        raise ValueError("deep")
                except ValueError:
                    pass
                assert Vectors.get() is b2
            assert Vectors.get() is b1
        assert Vectors.get() is None


# ---------------------------------------------------------------------------
# A3: Reentrancy / recursion
# ---------------------------------------------------------------------------


class TestReentrancy:
    """Vectors.use supports recursive/reentrant usage."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_recursive_use(self):
        results = []

        def recurse(depth: int, backend: FakeBackend):
            with Vectors.use(backend):
                results.append((depth, Vectors.get().name))
                if depth > 0:
                    recurse(depth - 1, FakeBackend(f"level-{depth - 1}"))
                # After recursion returns, our backend is restored
                results.append((depth, Vectors.get().name))

        recurse(3, FakeBackend("level-3"))

        assert results == [
            (3, "level-3"),
            (2, "level-2"),
            (1, "level-1"),
            (0, "level-0"),
            (0, "level-0"),
            (1, "level-1"),
            (2, "level-2"),
            (3, "level-3"),
        ]
        assert Vectors.get() is None


# ---------------------------------------------------------------------------
# A4: Explicit bind vs use
# ---------------------------------------------------------------------------


class TestBindVsUse:
    """Vectors.bind is sticky; Vectors.use restores previous."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_bind_overrides_current(self):
        b1 = FakeBackend("first")
        b2 = FakeBackend("second")
        Vectors.bind(b1)
        Vectors.bind(b2)
        assert Vectors.get() is b2

    def test_use_restores_after_bind(self):
        outer = FakeBackend("outer")
        inner = FakeBackend("inner")
        Vectors.bind(outer)
        with Vectors.use(inner):
            assert Vectors.get() is inner
        # use() restores outer even though it was set via bind
        assert Vectors.get() is outer

    def test_bind_inside_use_persists_until_exit(self):
        outer = FakeBackend("outer")
        override = FakeBackend("override")
        with Vectors.use(outer):
            Vectors.bind(override)
            assert Vectors.get() is override
        # use() exit resets to what was there before use()
        assert Vectors.get() is None


# ---------------------------------------------------------------------------
# A5: Thread isolation (sync)
# ---------------------------------------------------------------------------


class TestThreadIsolation:
    """ContextVar provides per-thread isolation."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_two_threads_isolated(self):
        barrier = threading.Barrier(2)
        results: dict[str, Any] = {}

        def worker(name: str, backend: FakeBackend):
            with Vectors.use(backend):
                barrier.wait(timeout=5)
                results[name] = Vectors.get().name
                barrier.wait(timeout=5)

        t1 = threading.Thread(target=worker, args=("t1", FakeBackend("db-1")))
        t2 = threading.Thread(target=worker, args=("t2", FakeBackend("db-2")))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert results["t1"] == "db-1"
        assert results["t2"] == "db-2"

    def test_main_thread_unaffected_by_child(self):
        main_backend = FakeBackend("main")
        Vectors.bind(main_backend)

        child_saw = {}

        def child():
            child_saw["before"] = Vectors.get()
            Vectors.bind(FakeBackend("child"))
            child_saw["during"] = Vectors.get().name

        t = threading.Thread(target=child)
        t.start()
        t.join(timeout=5)

        # Main thread backend untouched
        assert Vectors.get() is main_backend
        assert child_saw["before"] is None
        assert child_saw["during"] == "child"


# ---------------------------------------------------------------------------
# A6: Task isolation (async)
# ---------------------------------------------------------------------------


class TestAsyncTaskIsolation:
    """ContextVar provides per-task isolation in asyncio."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    @pytest.mark.asyncio
    async def test_two_tasks_isolated(self):
        started = asyncio.Event()
        results: dict[str, Any] = {}

        async def task(name: str, backend: FakeBackend, peer_event: asyncio.Event):
            with Vectors.use(backend):
                peer_event.set()
                await started.wait()
                results[name] = Vectors.get().name

        e1 = asyncio.Event()
        e2 = asyncio.Event()

        t1 = asyncio.create_task(task("t1", FakeBackend("async-1"), e1))
        t2 = asyncio.create_task(task("t2", FakeBackend("async-2"), e2))

        await e1.wait()
        await e2.wait()
        started.set()

        await t1
        await t2

        assert results["t1"] == "async-1"
        assert results["t2"] == "async-2"

    @pytest.mark.asyncio
    async def test_task_does_not_leak_to_parent(self):
        parent_backend = FakeBackend("parent")
        Vectors.bind(parent_backend)

        child_saw = {}

        async def child():
            child_saw["inherited"] = Vectors.get() is not None
            with Vectors.use(FakeBackend("child")):
                child_saw["during"] = Vectors.get().name
            child_saw["after"] = Vectors.get()

        await asyncio.create_task(child())

        # Parent backend untouched (asyncio tasks copy context)
        assert Vectors.get() is parent_backend

    @pytest.mark.asyncio
    async def test_concurrent_use_no_leakage(self):
        """Many concurrent tasks each see only their own backend."""
        results: dict[int, str] = {}
        count = 20
        ready = asyncio.Event()
        ready_count = {"n": 0}
        lock = asyncio.Lock()

        async def worker(idx: int):
            backend = FakeBackend(f"worker-{idx}")
            with Vectors.use(backend):
                async with lock:
                    ready_count["n"] += 1
                    if ready_count["n"] == count:
                        ready.set()
                await ready.wait()
                results[idx] = Vectors.get().name

        await asyncio.gather(*(worker(i) for i in range(count)))

        for i in range(count):
            assert results[i] == f"worker-{i}"


# ---------------------------------------------------------------------------
# A7: Proxy forwarding
# ---------------------------------------------------------------------------


class TestProxyForwarding:
    """All common backend methods are properly forwarded."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    @pytest.mark.asyncio
    async def test_forwards_arbitrary_methods(self):
        mock = MagicMock(spec=VectorBackend)
        Vectors.bind(mock)
        await Vectors.create_index("test_idx", 128)
        mock.create_index.assert_called_once_with("test_idx", 128)

    def test_forwards_properties(self):
        mock = MagicMock()
        mock.is_active = True
        Vectors.bind(mock)
        assert Vectors.is_active is True

    def test_attribute_error_on_missing(self):
        mock = MagicMock(spec=[])  # Empty spec - no attributes
        Vectors.bind(mock)
        with pytest.raises(AttributeError):
            Vectors.nonexistent_method()

    @pytest.mark.asyncio
    async def test_create_index_forwarded(self):
        mock = MagicMock(spec=VectorBackend)
        Vectors.bind(mock)
        await Vectors.create_index("idx", 256, metric="l2")
        mock.create_index.assert_called_once_with("idx", 256, metric="l2")

    @pytest.mark.asyncio
    async def test_delete_vectors_forwarded(self):
        mock = MagicMock(spec=VectorBackend)
        Vectors.bind(mock)
        await Vectors.delete_vectors("idx", ["a", "b"])
        mock.delete_vectors.assert_called_once_with("idx", ["a", "b"])

    @pytest.mark.asyncio
    async def test_delete_index_forwarded(self):
        mock = MagicMock(spec=VectorBackend)
        Vectors.bind(mock)
        await Vectors.delete_index("idx")
        mock.delete_index.assert_called_once_with("idx")

    def test_get_with_args_forwarded(self):
        mock = MagicMock()
        mock.get.return_value = {"id": "abc"}
        Vectors.bind(mock)
        result = Vectors.get("config_key")
        mock.get.assert_called_once_with("config_key")
        assert result == {"id": "abc"}

    def test_get_with_args_requires_bound_backend(self):
        Vectors.clear()
        with pytest.raises(RuntimeError, match="No Vectors backend bound"):
            Vectors.get("config_key")


# ---------------------------------------------------------------------------
# F: Performance sanity
# ---------------------------------------------------------------------------


class TestPerformanceSanity:
    """Rapid backend cycling should not leak or error."""

    def setup_method(self):
        Vectors.clear()

    def teardown_method(self):
        Vectors.clear()

    def test_100_rapid_use_cycles(self):
        for i in range(100):
            backend = FakeBackend(f"cycle-{i}")
            with Vectors.use(backend):
                assert Vectors.get() is backend
        assert Vectors.get() is None

    def test_100_nested_contexts(self):
        """Deeply nested use() calls all restore correctly."""
        backends = [FakeBackend(f"depth-{i}") for i in range(100)]
        tokens = []

        for b in backends:
            token = _CURRENT_VECTORS.set(b)
            tokens.append(token)

        assert _CURRENT_VECTORS.get() is backends[-1]

        for token in reversed(tokens):
            _CURRENT_VECTORS.reset(token)

        assert _CURRENT_VECTORS.get() is None

    @pytest.mark.asyncio
    async def test_100_concurrent_tasks(self):
        """100 concurrent async tasks with isolated backends."""
        results: dict[int, str] = {}

        async def worker(idx: int):
            backend = FakeBackend(f"task-{idx}")
            with Vectors.use(backend):
                await asyncio.sleep(0)
                results[idx] = Vectors.get().name

        await asyncio.gather(*(worker(i) for i in range(100)))

        for i in range(100):
            assert results[i] == f"task-{i}"
