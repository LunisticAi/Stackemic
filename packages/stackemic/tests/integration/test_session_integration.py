"""Integration tests for Session across pipeline, adapter, and streaming.

Covers:
- B1: Sync handler uses Session correctly
- B2: Async handler uses Session correctly
- B3: Exception path cleanup
- C1: Streaming Session retained across yields
- C2: Streaming cleanup
- D1: Parallel requests with different sessions
"""

from __future__ import annotations

import asyncio

import pytest
from stackemic.core.session import Session

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FakeDB:
    """Minimal fake database session for integration tests."""

    def __init__(self, label: str = "default"):
        self.label = label
        self.committed = False
        self.closed = False

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


# ---------------------------------------------------------------------------
# B1/B2: Handler session binding
# ---------------------------------------------------------------------------


class TestHandlerSessionBinding:
    """Session is available within route handlers."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_sync_handler_sees_session(self):
        """A sync handler can access Session.get() when bound."""
        seen = {}

        db = FakeDB("handler-db")
        with Session.use(db):
            seen["session"] = Session.get()
            seen["label"] = Session.get().label

        assert seen["session"] is db
        assert seen["label"] == "handler-db"

    @pytest.mark.asyncio
    async def test_async_handler_sees_session(self):
        """An async handler can access Session.get() when bound."""
        seen = {}

        db = FakeDB("async-db")
        with Session.use(db):
            await asyncio.sleep(0)  # Simulate async work
            seen["session"] = Session.get()
            seen["label"] = Session.get().label

        assert seen["session"] is db
        assert seen["label"] == "async-db"


# ---------------------------------------------------------------------------
# B3: Exception path cleanup
# ---------------------------------------------------------------------------


class TestExceptionPathCleanup:
    """Session is cleaned up even when handlers throw."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_session_cleared_after_sync_exception(self):
        db = FakeDB()
        try:
            with Session.use(db):
                assert Session.get() is db
                raise ValueError("handler error")
        except ValueError:
            pass
        assert Session.get() is None

    @pytest.mark.asyncio
    async def test_session_cleared_after_async_exception(self):
        db = FakeDB()
        try:
            with Session.use(db):
                await asyncio.sleep(0)
                assert Session.get() is db
                raise ValueError("async handler error")
        except ValueError:
            pass
        assert Session.get() is None

    def test_adapter_pattern_bind_clear_on_error(self):
        """Simulate adapter lifecycle: bind → handler → error → clear."""
        db = FakeDB("adapter")
        try:
            Session.bind(db)
            assert Session.get() is db
            raise RuntimeError("handler crash")
        except RuntimeError:
            pass
        finally:
            Session.clear()
        assert Session.get() is None


# ---------------------------------------------------------------------------
# C1/C2: Streaming Session retention and cleanup
# ---------------------------------------------------------------------------


class TestStreamingSession:
    """Session remains bound across streaming yields."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    @pytest.mark.asyncio
    async def test_session_retained_across_yields(self):
        """StreamingContext rebinds session on each chunk."""
        from stackemic.stream.stream_context import StreamingContext

        db = FakeDB("stream-db")
        seen_during: list[str] = []

        def sync_gen():
            for i in range(5):
                seen_during.append(Session.get().label if Session.get() else "NONE")
                yield f"chunk-{i}"

        ctx = StreamingContext(sync_gen(), db, Session)
        chunks = []
        async for chunk in ctx:
            chunks.append(chunk)

        assert chunks == [f"chunk-{i}" for i in range(5)]
        assert all(label == "stream-db" for label in seen_during)

    @pytest.mark.asyncio
    async def test_session_cleared_after_stream_ends(self):
        """After stream completes, session is cleared."""
        from stackemic.stream.stream_context import StreamingContext

        db = FakeDB("stream-cleanup")

        def sync_gen():
            yield "only-chunk"

        ctx = StreamingContext(sync_gen(), db, Session)
        async for _ in ctx:
            pass

        # StreamingContext._cleanup calls Session.clear()
        assert Session.get() is None

    @pytest.mark.asyncio
    async def test_session_cleared_after_stream_error(self):
        """Session cleaned up even if generator raises."""
        from stackemic.stream.stream_context import StreamingContext

        db = FakeDB("error-stream")

        def error_gen():
            yield "ok"
            raise ValueError("mid-stream error")

        ctx = StreamingContext(error_gen(), db, Session)
        chunks = []
        with pytest.raises(ValueError, match="mid-stream error"):
            async for chunk in ctx:
                chunks.append(chunk)

        assert chunks == ["ok"]
        assert Session.get() is None

    @pytest.mark.asyncio
    async def test_async_generator_session_binding(self):
        """Async generator also gets session bound per chunk."""
        from stackemic.stream.stream_context import StreamingContext

        db = FakeDB("async-stream")
        seen: list[str] = []

        async def async_gen():
            for i in range(3):
                seen.append(Session.get().label if Session.get() else "NONE")
                yield f"async-{i}"

        ctx = StreamingContext(async_gen(), db, Session)
        chunks = []
        async for chunk in ctx:
            chunks.append(chunk)

        assert chunks == ["async-0", "async-1", "async-2"]
        assert all(label == "async-stream" for label in seen)


# ---------------------------------------------------------------------------
# C: Stream state isolation
# ---------------------------------------------------------------------------


class TestStreamStateIsolation:
    """Stream.state is isolated per-context."""

    def test_stream_state_basic(self):
        from stackemic.stream.stream import Stream, stream_context

        with stream_context():
            Stream["key"] = "value"
            assert Stream["key"] == "value"
            Stream.clear()
            assert Stream.state == {}

    def test_stream_enter_exit(self):
        from stackemic.stream.stream import Stream, is_streaming_active, stream_context

        assert not is_streaming_active()
        with stream_context():
            assert is_streaming_active()
            assert Stream.state == {}
            Stream["data"] = "test"
            assert Stream["data"] == "test"
        assert not is_streaming_active()
        with pytest.raises(RuntimeError, match="streaming endpoint"):
            Stream.get("data")


# ---------------------------------------------------------------------------
# D1: Parallel request isolation
# ---------------------------------------------------------------------------


class TestParallelRequestIsolation:
    """Multiple concurrent requests each get their own session."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    @pytest.mark.asyncio
    async def test_parallel_requests_isolated(self):
        """Simulate two concurrent requests with different sessions."""
        results: dict[str, str] = {}
        both_ready = asyncio.Event()
        ready_count = {"n": 0}
        lock = asyncio.Lock()

        async def handle_request(name: str, db: FakeDB):
            with Session.use(db):
                async with lock:
                    ready_count["n"] += 1
                    if ready_count["n"] == 2:
                        both_ready.set()
                await both_ready.wait()
                results[name] = Session.get().label

        db1 = FakeDB("request-1")
        db2 = FakeDB("request-2")

        await asyncio.gather(
            handle_request("r1", db1),
            handle_request("r2", db2),
        )

        assert results["r1"] == "request-1"
        assert results["r2"] == "request-2"

    @pytest.mark.asyncio
    async def test_many_parallel_requests(self):
        """20 concurrent requests each see their own session."""
        count = 20
        results: dict[int, str] = {}
        all_ready = asyncio.Event()
        ready_count = {"n": 0}
        lock = asyncio.Lock()

        async def handle_request(idx: int):
            db = FakeDB(f"req-{idx}")
            with Session.use(db):
                async with lock:
                    ready_count["n"] += 1
                    if ready_count["n"] == count:
                        all_ready.set()
                await all_ready.wait()
                results[idx] = Session.get().label

        await asyncio.gather(*(handle_request(i) for i in range(count)))

        for i in range(count):
            assert results[i] == f"req-{i}"

    @pytest.mark.asyncio
    async def test_streaming_and_sync_concurrent(self):
        """A streaming request and a sync request don't interfere."""
        from stackemic.stream.stream_context import StreamingContext

        sync_result = {}
        stream_chunks: list[str] = []

        async def sync_handler():
            db = FakeDB("sync-req")
            with Session.use(db):
                await asyncio.sleep(0.01)  # Overlap with stream
                sync_result["label"] = Session.get().label

        async def stream_handler():
            db = FakeDB("stream-req")

            def gen():
                for i in range(3):
                    yield f"s-{i}"

            ctx = StreamingContext(gen(), db, Session)
            async for chunk in ctx:
                stream_chunks.append(chunk)
                await asyncio.sleep(0.01)  # Overlap with sync

        await asyncio.gather(sync_handler(), stream_handler())

        assert sync_result["label"] == "sync-req"
        assert stream_chunks == ["s-0", "s-1", "s-2"]


# ---------------------------------------------------------------------------
# Edge: bind_session_across_yields helper
# ---------------------------------------------------------------------------


class TestBindSessionAcrossYields:
    """Test the bind_session_across_yields utility."""

    def setup_method(self):
        Session.clear()

    def teardown_method(self):
        Session.clear()

    def test_returns_original_if_no_session(self):
        from stackemic.stream.stream import bind_session_across_yields

        gen = iter([1, 2, 3])
        result = bind_session_across_yields(gen, Session)
        # No session bound → returns original
        assert result is gen

    def test_wraps_when_session_bound(self):
        from stackemic.stream.stream import bind_session_across_yields
        from stackemic.stream.stream_context import StreamingContext

        db = FakeDB("wrap-test")
        Session.bind(db)
        gen = iter([1, 2, 3])
        result = bind_session_across_yields(gen, Session)
        assert isinstance(result, StreamingContext)
        Session.clear()

    def test_returns_original_if_proxy_is_none(self):
        from stackemic.stream.stream import bind_session_across_yields

        gen = iter([1, 2, 3])
        result = bind_session_across_yields(gen, None)
        assert result is gen
