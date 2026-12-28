from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest
from stackemic.adapters.lancedb import LanceDB
from stackemic.core.identity.tenancy import tenant_scope
from stackemic.embeddings import DeterministicEmbedder, EmbeddingRuntime, Embeddings
from stackemic.vectors import (
    Embed,
    Key,
    Tenant,
    Vector,
    VectorError,
    VectorModel,
    VectorRebuildRequiredError,
    Vectors,
)


class RebuildDoc(VectorModel):
    __tablename__ = "rebuild_docs"

    id: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]


class RebuildTenantDoc(VectorModel):
    __tablename__ = "rebuild_tenant_docs"

    id: Key[str]
    tenant_id: Tenant[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]


class RebuildFilteredDoc(VectorModel):
    __tablename__ = "rebuild_filtered_docs"
    __vector__ = {"filter_indexes": {"kind": "bitmap"}}

    id: Key[str]
    kind: str
    text: Embed[Literal["semantic"]]
    vector: Vector[3]


class PlainVector(VectorModel):
    __tablename__ = "rebuild_plain_vectors"

    id: Key[str]
    vector: Vector[3]


def _runtime(**options) -> EmbeddingRuntime:
    return EmbeddingRuntime({"semantic": DeterministicEmbedder(3, **options)})


@pytest.fixture
def backend(tmp_path: Path):
    return LanceDB(uri=str(tmp_path / "lancedb")).build_vector_backend(files=None).backend


async def _seed(backend, runtime, count: int = 5) -> None:
    with Vectors.use(backend), Embeddings.use(runtime):
        await Vectors.add_all([RebuildDoc(id=f"d{i}", text=f"text {i}") for i in range(count)])


def _vectors(backend, table: str = "rebuild_docs") -> dict[str, list[float]]:
    rows = backend.table(table).to_arrow().to_pylist()
    return {row["id"]: [float(value) for value in row["vector"]] for row in rows}


@pytest.mark.asyncio
async def test_changed_identity_blocks_queries_until_rebuild(backend) -> None:
    await _seed(backend, _runtime())
    new = _runtime(document_prefix="d: ")

    with Vectors.use(backend), Embeddings.use(new):
        with pytest.raises(VectorRebuildRequiredError, match=r"Vectors\.rebuild\(RebuildDoc\)"):
            await Vectors.resource(RebuildDoc).query(query="text 1").search()

        result = await Vectors.rebuild(RebuildDoc, page_size=2)

        assert (result.rows, result.resumed) == (5, False)
        hits = await Vectors.resource(RebuildDoc).query(query="text 1").limit(1).search()
        assert len(hits.results) == 1

    expected = DeterministicEmbedder(3, document_prefix="d: ").embed(
        [f"d: text {i}" for i in range(5)]
    )
    assert _vectors(backend) == {
        f"d{i}": pytest.approx(vector) for i, vector in enumerate(expected.vectors)
    }


@pytest.mark.asyncio
async def test_a_rebuilt_index_keeps_its_filter_indexes(backend) -> None:
    with Vectors.use(backend), Embeddings.use(_runtime()):
        await Vectors.add_all(
            [RebuildFilteredDoc(id=f"d{i}", kind=f"k{i % 2}", text=f"text {i}") for i in range(4)]
        )

    with Vectors.use(backend), Embeddings.use(_runtime(document_prefix="d: ")):
        await Vectors.rebuild(RebuildFilteredDoc, page_size=2)

    table = backend.table("rebuild_filtered_docs")
    assert [(index.name, index.columns) for index in table.list_indices()] == [
        ("kind_idx", ["kind"])
    ]
    assert table.index_stats("kind_idx").num_unindexed_rows == 0


@pytest.mark.asyncio
async def test_search_many_is_blocked_too(backend) -> None:
    await _seed(backend, _runtime())

    with Vectors.use(backend), Embeddings.use(_runtime(query_prefix="q: ")):
        with pytest.raises(VectorRebuildRequiredError):
            await Vectors.resource(RebuildDoc).search_many(texts=["a", "b"])


@pytest.mark.asyncio
async def test_staging_index_is_removed_after_a_rebuild(backend) -> None:
    await _seed(backend, _runtime())

    with Vectors.use(backend), Embeddings.use(_runtime(document_prefix="d: ")):
        await Vectors.rebuild(RebuildDoc)
        names = {info.name for info in await backend.list_indexes()}

    assert "rebuild_docs__rebuild" not in names
    assert "rebuild_docs" in names


@pytest.mark.asyncio
async def test_rebuild_resumes_from_a_complete_staging_copy(backend, monkeypatch) -> None:
    await _seed(backend, _runtime())
    new = _runtime(document_prefix="d: ")
    original_create = backend.create_index
    crashed = {"done": False}

    async def create_index(name, *args, **kwargs):
        if (
            name == "rebuild_docs"
            and not crashed["done"]
            and "rebuild_docs__rebuild" in {info.name for info in await backend.list_indexes()}
        ):
            crashed["done"] = True
            raise RuntimeError("crash while recreating the index")
        return await original_create(name, *args, **kwargs)

    monkeypatch.setattr(backend, "create_index", create_index)

    with Vectors.use(backend), Embeddings.use(new):
        with pytest.raises(RuntimeError, match="crash"):
            await Vectors.rebuild(RebuildDoc)
        names = {info.name for info in await backend.list_indexes()}
        assert names == {"rebuild_docs__rebuild"}

        result = await Vectors.rebuild(RebuildDoc)

    assert (result.rows, result.resumed) == (5, True)
    assert len(_vectors(backend)) == 5


@pytest.mark.asyncio
async def test_rebuild_of_a_missing_index_creates_it_empty(backend) -> None:
    with Vectors.use(backend), Embeddings.use(_runtime()):
        result = await Vectors.rebuild(RebuildDoc)

    assert (result.rows, result.resumed) == (0, False)
    assert _vectors(backend) == {}


@pytest.mark.asyncio
async def test_rebuild_refuses_a_tenant_context(backend) -> None:
    with Vectors.use(backend), Embeddings.use(_runtime()), tenant_scope("t1"):
        with pytest.raises(VectorError, match="tenant"):
            await Vectors.rebuild(RebuildTenantDoc)


@pytest.mark.asyncio
async def test_rebuild_rebuilds_every_tenant_of_a_tenant_scoped_index(backend) -> None:
    with Vectors.use(backend), Embeddings.use(_runtime()):
        for tenant in ("t1", "t2"):
            with tenant_scope(tenant):
                await Vectors.add_all([RebuildTenantDoc(id="x", tenant_id=tenant, text="same")])

    with Vectors.use(backend), Embeddings.use(_runtime(document_prefix="d: ")):
        result = await Vectors.rebuild(RebuildTenantDoc)

    assert result.rows == 2
    assert len(_vectors(backend, "rebuild_tenant_docs")) == 2


@pytest.mark.asyncio
async def test_rebuild_needs_an_embed_text_field(backend) -> None:
    with Vectors.use(backend), Embeddings.use(_runtime()):
        with pytest.raises(VectorError, match="Embed"):
            await Vectors.rebuild(PlainVector)


@pytest.mark.asyncio
async def test_an_interrupted_rebuild_of_a_current_index_keeps_every_row(
    backend, monkeypatch
) -> None:
    runtime = _runtime()
    await _seed(backend, runtime)
    original_upsert = backend.upsert_vectors
    staged = {"pages": 0}

    async def upsert_vectors(*args, **kwargs):
        if kwargs.get("index_name") == "rebuild_docs__rebuild":
            staged["pages"] += 1
            if staged["pages"] == 2:
                raise RuntimeError("crash while filling the staging index")
        return await original_upsert(*args, **kwargs)

    monkeypatch.setattr(backend, "upsert_vectors", upsert_vectors)

    with Vectors.use(backend), Embeddings.use(runtime):
        try:
            first = await Vectors.rebuild(RebuildDoc, page_size=2)
        except RuntimeError:
            first = None
        second = await Vectors.rebuild(RebuildDoc, page_size=2)
        names = {info.name for info in await backend.list_indexes()}

    assert first is not None, "a rebuild of a current index must not touch a staging index"
    assert (first.rows, first.resumed) == (0, False)
    assert (second.rows, second.resumed) == (0, False)
    assert names == {"rebuild_docs"}
    assert len(_vectors(backend)) == 5
