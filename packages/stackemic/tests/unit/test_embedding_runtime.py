from __future__ import annotations

import asyncio
import threading
from typing import Sequence

import pytest
from stackemic.embeddings import (
    DeterministicEmbedder,
    EmbeddingBatch,
    EmbeddingError,
    EmbeddingRuntime,
    MemoryEmbeddingCache,
    ThreadExecution,
)


class RecordingEmbedder(DeterministicEmbedder):
    def __init__(self, *args, token_count: int | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[list[str]] = []
        self.token_count = token_count
        self.gate: threading.Event | None = None
        self.entered = threading.Event()

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.calls.append(list(texts))
        if self.gate is not None and len(self.calls) == 1:
            self.entered.set()
            assert self.gate.wait(5)
        batch = super().embed(texts)
        return EmbeddingBatch(batch.vectors, token_count=self.token_count)


class LoadingEmbedder(DeterministicEmbedder):
    """Records the thread of each `load()`; raises `failure` while it is set."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.loads: list[int] = []
        self.failure: Exception | None = None

    def load(self) -> None:
        if self.failure is not None:
            raise self.failure
        self.loads.append(threading.get_ident())


class Instrumentor:
    def __init__(self) -> None:
        self.batches: list[dict] = []
        self.caches: list[dict] = []

    def record_embedding_batch(self, **fields) -> None:
        self.batches.append(fields)

    def record_embedding_cache(self, **fields) -> None:
        self.caches.append(fields)


def _runtime(embedder, **kwargs) -> EmbeddingRuntime:
    return EmbeddingRuntime({"semantic": embedder}, **kwargs)


@pytest.mark.asyncio
async def test_input_order_is_kept_and_duplicates_are_embedded_once() -> None:
    embedder = RecordingEmbedder(3)
    runtime = _runtime(embedder)
    texts = ["bb", "a", "bb", "ccc"]

    vectors = await runtime.embed("semantic", texts, role="document")

    expected = DeterministicEmbedder(3).embed(texts).vectors
    assert vectors == expected
    assert sorted(text for call in embedder.calls for text in call) == ["a", "bb", "ccc"]
    assert await runtime.embed("semantic", [], role="query") == []


@pytest.mark.asyncio
async def test_second_identical_call_is_all_cache_hits() -> None:
    embedder = RecordingEmbedder(3)
    runtime = _runtime(embedder)
    await runtime.embed("semantic", ["a", "b"], role="query")
    await runtime.embed("semantic", ["a", "b"], role="query")

    assert len(embedder.calls) == 1
    counters = runtime.stats().by_embedding["semantic"]
    assert (counters.calls, counters.texts, counters.cache_hits) == (2, 4, 2)


@pytest.mark.asyncio
async def test_a_disabled_cache_embeds_again() -> None:
    embedder = RecordingEmbedder(3)
    runtime = _runtime(embedder, cache=MemoryEmbeddingCache(0))
    await runtime.embed("semantic", ["a"], role="query")
    await runtime.embed("semantic", ["a"], role="query")

    assert len(embedder.calls) == 2


@pytest.mark.asyncio
async def test_prefixes_follow_the_role_and_the_cache_key_separates_roles() -> None:
    embedder = RecordingEmbedder(3, query_prefix="q: ", document_prefix="d: ")
    runtime = _runtime(embedder)

    query = await runtime.embed("semantic", ["x"], role="query")
    document = await runtime.embed("semantic", ["x"], role="document")

    assert embedder.calls == [["q: x"], ["d: x"]]
    assert query != document
    assert query == DeterministicEmbedder(3).embed(["q: x"]).vectors


@pytest.mark.asyncio
async def test_chunks_respect_batch_size_and_sort_longest_first() -> None:
    embedder = RecordingEmbedder(3, batch_size=2)
    runtime = _runtime(embedder)
    texts = ["a", "cccc", "bb", "ddddd", "eee"]

    vectors = await runtime.embed("semantic", texts, role="document")

    assert embedder.calls == [["ddddd", "cccc"], ["eee", "bb"], ["a"]]
    assert vectors == DeterministicEmbedder(3).embed(texts).vectors


@pytest.mark.asyncio
async def test_query_lane_goes_before_remaining_document_chunks() -> None:
    embedder = RecordingEmbedder(3, batch_size=1)
    embedder.gate = threading.Event()
    runtime = _runtime(embedder)
    documents = [f"doc-{i}" for i in range(10)]

    bulk = asyncio.create_task(runtime.embed("semantic", documents, role="document"))
    await asyncio.to_thread(embedder.entered.wait, 5)
    await asyncio.sleep(0.05)
    query = asyncio.create_task(runtime.embed("semantic", ["the-query"], role="query"))
    await asyncio.sleep(0.05)
    embedder.gate.set()
    await asyncio.gather(bulk, query)

    assert embedder.calls[1] == ["the-query"]
    assert len(embedder.calls) == 11


@pytest.mark.asyncio
async def test_calls_to_one_embedder_never_overlap() -> None:
    active = 0
    peak = 0
    lock = threading.Lock()

    class Overlap(RecordingEmbedder):
        def embed(self, texts):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                return super().embed(texts)
            finally:
                with lock:
                    active -= 1

    runtime = _runtime(Overlap(3, batch_size=1))
    await asyncio.gather(
        runtime.embed("semantic", [f"a{i}" for i in range(5)], role="document"),
        runtime.embed("semantic", [f"b{i}" for i in range(5)], role="query"),
    )
    assert peak == 1


@pytest.mark.asyncio
async def test_wrong_vector_count_raises_result_mismatch() -> None:
    class Short(RecordingEmbedder):
        def embed(self, texts):
            return EmbeddingBatch(super().embed(texts).vectors[:-1])

    runtime = _runtime(Short(3))
    with pytest.raises(EmbeddingError) as error:
        await runtime.embed("semantic", ["a", "b"], role="query")
    assert error.value.code == "embedding_result_mismatch"
    assert runtime.stats().by_embedding["semantic"].errors == 1


@pytest.mark.asyncio
async def test_wrong_dimensions_raise_result_mismatch() -> None:
    class Wide(RecordingEmbedder):
        def embed(self, texts):
            return EmbeddingBatch([[0.0] * 5 for _ in texts])

    with pytest.raises(EmbeddingError) as error:
        await _runtime(Wide(3)).embed("semantic", ["a"], role="query")
    assert error.value.code == "embedding_result_mismatch"


@pytest.mark.asyncio
async def test_provider_exception_becomes_embedding_failed_with_cause() -> None:
    class Broken(RecordingEmbedder):
        def embed(self, texts):
            raise RuntimeError("boom")

    with pytest.raises(EmbeddingError) as error:
        await _runtime(Broken(3)).embed("semantic", ["a"], role="query")
    assert error.value.code == "embedding_failed"
    assert isinstance(error.value.__cause__, RuntimeError)


@pytest.mark.asyncio
async def test_unknown_name_raises_not_configured() -> None:
    with pytest.raises(EmbeddingError) as error:
        await _runtime(RecordingEmbedder(3)).embed("other", ["a"], role="query")
    assert error.value.code == "embedding_not_configured"
    assert error.value.status == 500


@pytest.mark.asyncio
async def test_stats_and_instrumentor_receive_batches_tokens_and_cache() -> None:
    instrumentor = Instrumentor()
    embedder = RecordingEmbedder(3, batch_size=2, token_count=7)
    runtime = _runtime(embedder, instrumentor_resolver=lambda: instrumentor)

    await runtime.embed("semantic", ["a", "b", "c"], role="document")
    await runtime.embed("semantic", ["a"], role="document")

    counters = runtime.stats().by_embedding["semantic"]
    assert (counters.calls, counters.texts, counters.cache_hits) == (2, 4, 1)
    assert counters.batches == 2
    assert counters.tokens == 14
    assert counters.seconds >= 0
    assert [(b["embedding"], b["role"], b["texts"], b["tokens"]) for b in instrumentor.batches] == [
        ("semantic", "document", 2, 7),
        ("semantic", "document", 1, 7),
    ]
    assert instrumentor.caches == [
        {"embedding": "semantic", "role": "document", "hits": 0, "misses": 3},
        {"embedding": "semantic", "role": "document", "hits": 1, "misses": 0},
    ]


@pytest.mark.asyncio
async def test_stop_fails_pending_work_and_runtime_can_restart() -> None:
    embedder = RecordingEmbedder(3, batch_size=1)
    embedder.gate = threading.Event()
    runtime = _runtime(embedder)
    await runtime.start()
    pending = asyncio.create_task(runtime.embed("semantic", ["a", "b", "c"], role="document"))
    await asyncio.to_thread(embedder.entered.wait, 5)
    await asyncio.sleep(0.05)
    stopper = asyncio.create_task(runtime.stop())
    await asyncio.sleep(0.05)
    embedder.gate.set()
    await stopper
    with pytest.raises(EmbeddingError):
        await pending

    await runtime.start()
    assert len(await runtime.embed("semantic", ["z"], role="query")) == 1
    await runtime.stop()


def test_calls_from_two_event_loops_at_once_both_finish() -> None:
    # A sync endpoint runs its own event loop; it shares the runtime with the server loop.
    embedder = RecordingEmbedder(3, batch_size=1)
    runtime = _runtime(embedder)
    results: dict[str, list[list[float]]] = {}

    def call(tag: str) -> None:
        texts = [f"{tag}{index}" for index in range(5)]
        results[tag] = asyncio.run(runtime.embed("semantic", texts, role="document"))

    threads = [threading.Thread(target=call, args=(tag,)) for tag in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert sorted(results) == ["a", "b"]
    assert all(len(vectors) == 5 for vectors in results.values())
    assert len(embedder.calls) == 10
    asyncio.run(runtime.stop())


def test_embed_sync_gives_the_vectors_of_embed() -> None:
    runtime = _runtime(RecordingEmbedder(3, query_prefix="q: "))

    blocking = runtime.embed_sync("semantic", ["x", "y"], role="query")
    awaited = asyncio.run(runtime.embed("semantic", ["x", "y"], role="query"))

    assert blocking == awaited
    assert runtime.embed_sync("semantic", [], role="query") == []
    asyncio.run(runtime.stop())


def test_one_string_instead_of_a_sequence_is_refused() -> None:
    runtime = _runtime(RecordingEmbedder(3))

    with pytest.raises(TypeError, match="sequence of texts"):
        runtime.embed_sync("semantic", "abc", role="query")  # type: ignore[arg-type]


def test_a_cache_that_is_not_an_embedding_cache_is_refused() -> None:
    with pytest.raises(TypeError, match="EmbeddingCache"):
        _runtime(RecordingEmbedder(3), cache=object())  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_warm_loads_a_thread_embedder_once_in_its_worker_thread() -> None:
    embedder = LoadingEmbedder(3)
    runtime = _runtime(embedder)
    try:
        assert not runtime.query_ready("semantic")
        await runtime.warm("semantic")
        await runtime.warm()
        assert runtime.query_ready("semantic")
        counters = runtime.stats().by_embedding["semantic"]
    finally:
        await runtime.stop()

    assert len(embedder.loads) == 1
    assert embedder.loads[0] != threading.get_ident()
    assert counters.warm_ups == 1


@pytest.mark.asyncio
async def test_a_successful_query_also_makes_the_query_worker_ready() -> None:
    embedder = LoadingEmbedder(3)
    runtime = _runtime(embedder)
    try:
        await runtime.embed("semantic", ["q"], role="query")
        assert runtime.query_ready("semantic")
        await runtime.warm("semantic")
    finally:
        await runtime.stop()

    assert embedder.loads == []


@pytest.mark.asyncio
async def test_a_failed_thread_warm_up_raises_embedding_failed_and_the_next_one_retries() -> None:
    embedder = LoadingEmbedder(3)
    embedder.failure = ValueError("no weights")
    runtime = _runtime(embedder)
    try:
        with pytest.raises(EmbeddingError) as error:
            await runtime.warm("semantic")
        assert not runtime.query_ready("semantic")
        embedder.failure = None
        await runtime.warm("semantic")
        assert runtime.query_ready("semantic")
    finally:
        await runtime.stop()

    assert error.value.code == "embedding_failed"
    assert isinstance(error.value.__cause__, ValueError)
    assert len(embedder.loads) == 1


@pytest.mark.asyncio
async def test_warm_on_start_warms_a_thread_embedder() -> None:
    embedder = LoadingEmbedder(3, execution=ThreadExecution(warm_on_start=True))
    runtime = _runtime(embedder)
    try:
        await runtime.start()
        await runtime.warm("semantic")
        assert runtime.query_ready("semantic")
    finally:
        await runtime.stop()

    assert len(embedder.loads) == 1


@pytest.mark.asyncio
async def test_stop_fails_a_pending_warm_up_and_query_ready_is_false() -> None:
    gate = threading.Event()

    class Blocking(LoadingEmbedder):
        def load(self) -> None:
            assert gate.wait(5)
            super().load()

    runtime = _runtime(Blocking(3))
    warming = asyncio.create_task(runtime.warm("semantic"))
    await asyncio.sleep(0.1)
    stopping = asyncio.create_task(runtime.stop())
    await asyncio.sleep(0.1)
    gate.set()
    await stopping
    with pytest.raises(EmbeddingError) as error:
        await warming

    assert error.value.code == "embedding_failed"
    assert not runtime.query_ready("semantic")


def test_warm_sync_warms_every_embedder_and_refuses_unknown_names() -> None:
    first, second = LoadingEmbedder(3), LoadingEmbedder(3)
    runtime = EmbeddingRuntime({"first": first, "second": second})
    try:
        runtime.warm_sync()
        assert runtime.query_ready("first") and runtime.query_ready("second")
        with pytest.raises(EmbeddingError) as warm_error:
            runtime.warm_sync("missing")
        with pytest.raises(EmbeddingError) as ready_error:
            runtime.query_ready("missing")
    finally:
        asyncio.run(runtime.stop())

    assert (len(first.loads), len(second.loads)) == (1, 1)
    assert warm_error.value.code == ready_error.value.code == "embedding_not_configured"
