from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from stackemic import (
    GET,
    POST,
    BaseModel,
    Embeddings,
    JobsConfig,
    SchemaManagementConfig,
    Stack,
    Stackemic,
    job,
)
from stackemic.databases import SQLite
from stackemic.embeddings import (
    DeterministicEmbedder,
    EmbeddingError,
    EmbeddingRuntime,
    MemoryEmbeddingCache,
    SQLiteEmbeddingCache,
)
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

_job_vectors: list[list[float]] = []


class EmbeddingProbe(Stack(BaseModel)):
    __tablename__ = "embedding_probes"

    name: str

    @GET("query")
    async def query(self, text: str) -> list[float]:
        return await Embeddings("semantic").query(text)

    @GET("document")
    async def document(self, text: str) -> list[float]:
        return (await Embeddings("semantic").documents([text]))[0]

    @GET("query_sync")
    def query_sync(self, text: str) -> list[float]:
        return Embeddings("semantic").sync.query(text)

    @GET("dimensions")
    async def dimensions(self) -> int:
        return Embeddings("semantic").identity.dimensions

    @POST("submit")
    def submit(self, text: str, key: str) -> str:
        return self.jobs.enqueue(
            EmbeddingProbe.embed_in_job, {"text": text}, idempotency_key=key
        ).id

    @job
    async def embed_in_job(self, text) -> None:
        _job_vectors.append(await Embeddings("semantic").query(text))
        async with self.job.finish("succeeded", "complete", {}):
            pass


def _app(tmp_path: Path, **kwargs) -> Stackemic:
    return Stackemic(
        "embeddings-proxy",
        stacks=[EmbeddingProbe],
        database=SQLite(str(tmp_path / "embeddings.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False}},
        embeddings={
            "semantic": DeterministicEmbedder(3, query_prefix="q: ", document_prefix="d: ")
        },
        **kwargs,
    )


def _path(app: Stackemic, method_name: str) -> str:
    return next(route.path for route in app.config.routes if route.method_name == method_name)


def test_embeddings_work_without_vectors(tmp_path: Path) -> None:
    app = _app(tmp_path)

    assert app.vector_backend is None
    assert app.embedding_runtime.names == frozenset({"semantic"})
    with TestClient(app.app) as client:
        response = client.get(_path(app, "query"), params={"text": "x"})
        assert response.status_code == 200
        assert response.json() == DeterministicEmbedder(3).embed(["q: x"]).vectors[0]
        assert client.get(_path(app, "dimensions")).json() == 3


def test_documents_apply_the_document_prefix(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app.app) as client:
        response = client.get(_path(app, "document"), params={"text": "x"})

    assert response.json() == DeterministicEmbedder(3).embed(["d: x"]).vectors[0]


def test_runtime_is_open_during_the_lifespan_and_stopped_after(tmp_path: Path) -> None:
    app = _app(tmp_path)
    assert app.embedding_runtime.running is False
    with TestClient(app.app):
        assert app.embedding_runtime.running is True
    assert app.embedding_runtime.running is False


def test_embedding_cache_option_reaches_the_runtime(tmp_path: Path) -> None:
    app = _app(tmp_path, embedding_cache=MemoryEmbeddingCache(0))
    with TestClient(app.app) as client:
        client.get(_path(app, "query"), params={"text": "x"})
        client.get(_path(app, "query"), params={"text": "x"})

    assert app.embedding_runtime.stats().by_embedding["semantic"].cache_hits == 0


def test_a_persistent_cache_keeps_vectors_across_restarts(tmp_path: Path) -> None:
    hits = []
    for _ in range(2):
        app = _app(tmp_path, embedding_cache=SQLiteEmbeddingCache(tmp_path / "vectors.db"))
        with TestClient(app.app) as client:
            client.get(_path(app, "query"), params={"text": "x"})
        hits.append(app.embedding_runtime.stats().by_embedding["semantic"].cache_hits)

    assert hits == [0, 1]


@pytest.mark.parametrize("value", [10, "cache", object()])
def test_embedding_cache_option_is_validated(tmp_path: Path, value: object) -> None:
    with pytest.raises(TypeError, match="embedding_cache"):
        _app(tmp_path, embedding_cache=value)


def test_a_sync_endpoint_embeds_through_the_sync_client(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app.app) as client:
        blocking = client.get(_path(app, "query_sync"), params={"text": "x"})
        awaited = client.get(_path(app, "query"), params={"text": "x"})

    assert blocking.status_code == 200, blocking.text
    assert blocking.json() == awaited.json()


def test_unknown_embedding_name_raises() -> None:
    runtime = EmbeddingRuntime({"semantic": DeterministicEmbedder(3)})

    async def run() -> None:
        with Embeddings.use(runtime):
            await Embeddings("other").query("x")

    with pytest.raises(EmbeddingError) as error:
        asyncio.run(run())
    assert error.value.code == "embedding_not_configured"


def test_unbound_proxy_raises() -> None:
    with pytest.raises(RuntimeError, match="No Embeddings runtime bound"):
        Embeddings("semantic")


def test_a_job_body_can_embed(tmp_path: Path) -> None:
    _job_vectors.clear()
    app = _app(tmp_path, jobs=JobsConfig(poll_interval_seconds=0.01))

    async def run() -> None:
        await initialize_runtime_on_startup(app)
        await app._managed_execution.start()
        try:
            await app.astack(EmbeddingProbe).submit(text="x", key="job-key")
        finally:
            await app._managed_execution.stop()
        assert await app.jobs.run_once() is True

    asyncio.run(run())
    assert _job_vectors == [DeterministicEmbedder(3).embed(["q: x"]).vectors[0]]
