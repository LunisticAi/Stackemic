"""The contract that every vector backend meets. Each test runs against every backend."""

from __future__ import annotations

import math
from contextlib import nullcontext
from datetime import timedelta
from typing import Any, Literal

import pytest
from stackemic import tenant_scope
from stackemic.adapters.lancedb import LanceDB
from stackemic.adapters.sqlite_vectors import SQLiteVectors
from stackemic.embeddings import DeterministicEmbedder
from stackemic.embeddings.runtime import EmbeddingRuntime
from stackemic.vectors import (
    Embed,
    Key,
    Tenant,
    Vector,
    VectorBackendProvider,
    VectorDimensionMismatchError,
    VectorError,
    VectorModel,
    Vectors,
)
from stackemic.vectors.backend import (
    VectorBackend,
    VectorIndexNotFoundError,
    VectorRebuildRequiredError,
)
from stackemic.vectors.query import VectorQuery
from stackemic.vectors.sync import VectorSync


class Note(VectorModel):
    __tablename__ = "contract_notes"
    __vector__ = {
        "fts": {"field": "text"},
        "filter_indexes": {"path": "btree", "kind": "bitmap"},
    }

    note_id: Key[str]
    path: str
    kind: str
    rank: int
    weight: float
    pinned: bool
    text: str
    vector: Vector[3]


class TenantNote(VectorModel):
    __tablename__ = "contract_tenant_notes"
    __vector__ = {"filter_indexes": {"team": "bitmap"}}

    note_id: Key[str]
    team: Tenant[str]
    vector: Vector[2]


class EmbeddedNote(VectorModel):
    __tablename__ = "contract_embedded_notes"

    note_id: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]


def _metric_model(metric_name: str) -> type[VectorModel]:
    class Measured(VectorModel):
        __tablename__ = f"contract_{metric_name}"
        __vector__ = {"metric": metric_name}

        id: str
        vector: Vector[2]

    return Measured


@pytest.fixture(params=["lancedb", "sqlite"])
def provider(request: pytest.FixtureRequest, tmp_path: Any) -> Any:
    if request.param == "lancedb":
        return LanceDB(uri=str(tmp_path / "lancedb"))
    return SQLiteVectors(path=tmp_path / "vectors.db")


@pytest.fixture
def backend(provider: Any) -> Any:
    return provider.build_vector_backend(files=None).backend


def _note(note_id: str, vector: list[float], **values: Any) -> Note:
    fields: dict[str, Any] = {
        "path": f"docs/{note_id}",
        "kind": "doc",
        "rank": 1,
        "weight": 0.5,
        "pinned": False,
        "text": "plain words",
    }
    return Note(note_id=note_id, id=note_id, vector=vector, **{**fields, **values})


async def _notes(backend: Any) -> VectorSync:
    sync = VectorSync(backend)
    await sync.add_all(
        [
            _note("a", [1.0, 0.0, 0.0], path="docs/a_1", rank=1, text="red apple"),
            _note("b", [0.9, 0.1, 0.0], path="docs/ab1", kind="mail", rank=2, text="green apple"),
            _note("c", [0.0, 1.0, 0.0], path="Docs/c", rank=3, weight=2.5, text="blue pear"),
            _note("d", [0.0, 0.0, 1.0], path="src/d", kind="code", pinned=True, text="red car"),
        ]
    )
    return sync


async def _ids(backend: Any, query: VectorQuery) -> list[str]:
    return [result.id for result in (await backend.query(query)).results]


def _near(vector: list[float] | None = None) -> VectorQuery:
    return VectorQuery.from_model(Note).semantic(vector or [1.0, 0.0, 0.0]).limit(10)


async def _scan(backend: Any, name: str = "contract_notes", **options: Any) -> Any:
    defaults = {"filters": {}, "fields": ["id"], "page_size": 2, "cursor": None, "snapshot": None}
    return await backend.scan_rows(name, **{**defaults, **options})


async def test_a_provider_builds_a_backend_and_names_its_search_modes(provider: Any) -> None:
    result = provider.build_vector_backend(files=None)

    assert isinstance(provider, VectorBackendProvider)
    assert isinstance(result.backend, VectorBackend)
    assert {"semantic", "fts", "hybrid"} <= set(provider.vector_backend_config()["search_modes"])
    assert await provider.check_vector_readiness(object()) is True


async def test_an_index_describes_what_it_stores(backend: Any) -> None:
    await _notes(backend)

    info = await backend.get_index_info("contract_notes")

    assert (info.dimension, info.metric, info.vector_count) == (3, "cosine", 4)
    assert info.config["upsert_key"] == "note_id"
    assert info.config["actual_vector_field"] == "vector"
    assert info.config["actual_field_types"] == {
        "id": "str",
        "note_id": "str",
        "path": "str",
        "kind": "str",
        "rank": "int",
        "weight": "float",
        "pinned": "bool",
        "text": "str",
        "vector": "vector<float32,3>",
    }
    assert [item.name for item in await backend.list_indexes()] == ["contract_notes"]


async def test_an_index_has_one_creation_and_one_deletion(backend: Any) -> None:
    await backend.create_index("plain", 2)
    with pytest.raises(Exception, match="plain"):
        await backend.create_index("plain", 2)
    await backend.delete_index("plain")

    with pytest.raises(VectorIndexNotFoundError):
        await backend.delete_index("plain")
    with pytest.raises(VectorIndexNotFoundError):
        await backend.get_index_info("plain")
    with pytest.raises(VectorIndexNotFoundError):
        await backend.query(_near())
    with pytest.raises(VectorIndexNotFoundError):
        await _scan(backend, "plain")


@pytest.mark.parametrize(("dimension", "metric"), [(0, "cosine"), (True, "cosine"), (2, "hamming")])
async def test_an_index_refuses_an_unknown_shape(backend: Any, dimension: Any, metric: str) -> None:
    with pytest.raises(ValueError, match="Vector index (dimension|metric) must be"):
        await backend.create_index("shape", dimension, metric)


async def test_a_repeated_schema_check_changes_nothing(backend: Any) -> None:
    sync = await _notes(backend)

    await sync.ensure_schema(Note)
    await VectorSync(backend).ensure_schema(Note)

    assert (await backend.get_index_info("contract_notes")).vector_count == 4


async def test_an_upsert_replaces_the_row_of_the_same_key(backend: Any) -> None:
    sync = await _notes(backend)

    assert await sync.add(_note("a", [0.0, 0.0, 1.0], kind="new", text="yellow")) == 1

    results = (await backend.query(_near([0.0, 0.0, 1.0]).where({"note_id": "a"}))).results
    assert [(item.id, item.metadata["kind"], item.score) for item in results] == [("a", "new", 1.0)]
    assert (await backend.get_index_info("contract_notes")).vector_count == 4
    assert await _ids(backend, VectorQuery.from_model(Note).fts("yellow")) == ["a"]
    assert "a" not in await _ids(backend, VectorQuery.from_model(Note).fts("apple"))


async def test_plain_vectors_and_undeclared_fields_are_stored(backend: Any) -> None:
    model = _metric_model("cosine")
    await backend.create_index("contract_cosine", 2)

    assert await backend.upsert_vectors("contract_cosine", iter([[1.0, 0.0], [0.0, 1.0]])) == 2
    await backend.upsert_vectors(
        "contract_cosine", [{"id": "0", "vector": [1.0, 0.0]}], [{"tags": ["x", "y"], "size": 3}]
    )

    query = VectorQuery.from_model(model).semantic([1.0, 0.0])
    first = (await backend.query(query)).results[0]
    assert (first.id, first.metadata) == ("0", {"tags": ["x", "y"], "size": 3})
    assert await _ids(backend, query.where({"tags": {"$contains": "y"}})) == ["0"]
    assert await _ids(backend, query.where({"tags": {"$contains": "z"}})) == []


async def test_a_refused_write_changes_nothing(backend: Any) -> None:
    await _notes(backend)
    good = {"id": "new", "note_id": "new", "vector": [1.0, 0.0, 0.0]}

    for bad, error in (
        ({"vector": [1.0, 0.0]}, VectorDimensionMismatchError),
        ({"vector": [math.nan, 0.0, 0.0]}, VectorError),
        ({"vector": [0.0, 0.0, 0.0]}, VectorError),
        ({"other": 1}, VectorError),
    ):
        with pytest.raises(error):
            await backend.upsert_vectors("contract_notes", [good, {**good, "id": "bad", **bad}])
    with pytest.raises(VectorError, match="upsert key"):
        await backend.upsert_vectors("contract_notes", [{"vector": [1.0, 0.0, 0.0]}])

    assert (await backend.get_index_info("contract_notes")).vector_count == 4


async def test_a_delete_counts_rows_and_respects_its_filters(backend: Any) -> None:
    await _notes(backend)

    delete = backend.delete_vectors
    assert await delete("contract_notes", []) == 0
    assert await delete("contract_notes", ["a", "missing"], filters={"kind": "mail"}) == 0
    assert await delete("contract_notes", ["a", "b", "missing"], filters={"kind": "doc"}) == 1
    with pytest.raises(VectorError, match="identity field"):
        await delete("contract_notes", ["b"], filters={"note_id": "b"})

    assert sorted(await _ids(backend, _near())) == ["b", "c", "d"]
    assert await _ids(backend, VectorQuery.from_model(Note).fts("apple")) == ["b"]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"kind": "doc"}, "ac"),
        ({"kind": ["mail", "code"]}, "bd"),
        ({"kind": {"$in": ["mail"]}}, "b"),
        ({"kind": {"$ne": "doc"}}, "bd"),
        ({"rank": {"$gte": 2, "$lt": 3}}, "b"),
        ({"weight": {"$gt": 0.5}}, "c"),
        ({"rank": {"$lte": 1}}, "ad"),
        ({"pinned": True}, "d"),
        ({"text": None}, ""),
        ({"text": {"$ne": None}}, "abcd"),
        ({"path": {"$prefix": "docs/"}}, "ab"),
        ({"path": {"$prefix": "docs/a_"}}, "a"),
        ({"path": {"$prefix": "docs/%"}}, ""),
        ({"$or": [{"kind": "mail"}, {"rank": 3, "pinned": False}]}, "bc"),
        ({"kind": "doc", "$or": [{"rank": 1}, {"rank": 2}]}, "a"),
        ({"kind": "it's"}, ""),
    ],
)
async def test_filters_select_the_same_rows(
    backend: Any, filters: dict[str, Any], expected: str
) -> None:
    await _notes(backend)

    assert "".join(sorted(await _ids(backend, _near().where(filters)))) == expected
    page = await _scan(backend, filters=filters, page_size=10)
    assert "".join(sorted(item["id"] for item in page.items)) == expected


@pytest.mark.parametrize(
    "filters",
    [
        {"kind": {"$regex": "x"}},
        {"$and": [{"kind": "doc"}]},
        {"$or": []},
        {"kind": []},
        {"kind; DROP TABLE x": "doc"},
        {"rank": math.inf},
        {"path": {"$prefix": 3}},
    ],
)
async def test_an_invalid_filter_is_an_error(backend: Any, filters: dict[str, Any]) -> None:
    await _notes(backend)

    with pytest.raises((ValueError, VectorError)):
        await _scan(backend, filters=filters)


@pytest.mark.parametrize(
    ("metric", "expected"),
    [
        ("cosine", [("near", 1.0, 0.0), ("side", 0.0, 1.0), ("far", -1.0, 2.0)]),
        ("l2", [("near", 1.0, 0.0), ("side", -1 / 3, 2.0), ("far", -0.6, 4.0)]),
        ("dot", [("near", 0.5, 0.0), ("side", 0.0, 1.0), ("far", -0.5, 2.0)]),
    ],
)
async def test_each_metric_gives_the_same_scores(
    backend: Any, metric: str, expected: list[tuple[str, float, float]]
) -> None:
    model = _metric_model(metric)
    await VectorSync(backend).add_all(
        [
            model(id="far", vector=[-1.0, 0.0]),
            model(id="near", vector=[1.0, 0.0]),
            model(id="side", vector=[0.0, 1.0]),
        ]
    )

    results = (await backend.query(VectorQuery.from_model(model).semantic([1.0, 0.0]))).results

    kinds = {"cosine": "cosine_similarity", "l2": "l2_relevance", "dot": "dot_relevance"}
    assert [result.id for result in results] == [row[0] for row in expected]
    assert [result.score for result in results] == pytest.approx([row[1] for row in expected])
    assert [result.raw_score for result in results] == pytest.approx([row[2] for row in expected])
    assert {(result.metric, result.score_kind) for result in results} == {(metric, kinds[metric])}


async def test_a_query_limits_selects_and_returns_vectors(backend: Any) -> None:
    await _notes(backend)

    results = await backend.query(
        _near().limit(2).select(["id", "kind", "vector"]), include_vectors=True
    )

    assert [result.id for result in results.results] == ["a", "b"]
    assert [result.metadata for result in results.results] == [{"kind": "doc"}, {"kind": "mail"}]
    assert results.results[1].vector == pytest.approx([0.9, 0.1, 0.0])
    assert (await backend.query(_near())).results[0].vector is None


async def test_a_query_without_a_limit_returns_ten_rows(backend: Any) -> None:
    model = _metric_model("l2")
    await VectorSync(backend).add_all(
        [model(id=str(number), vector=[float(number), 1.0]) for number in range(12)]
    )

    query = VectorQuery.from_model(model).semantic([0.0, 1.0])
    assert await _ids(backend, query) == [str(number) for number in range(10)]


async def test_a_batch_keeps_each_query_with_its_results(backend: Any) -> None:
    await _notes(backend)
    vectors = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]

    groups = await backend.query_many([_near(vector).limit(1) for vector in vectors])

    assert [[result.id for result in group.results] for group in groups] == [["a"], ["c"], ["d"]]
    assert await backend.query_many([]) == []
    with pytest.raises(VectorError, match="shared filters"):
        await backend.query_many([_near(), _near().where({"kind": "doc"})])
    with pytest.raises(VectorError, match="semantic queries"):
        await backend.query_many([_near(), VectorQuery.from_model(Note).fts("apple")])


async def test_a_query_vector_is_checked(backend: Any) -> None:
    await _notes(backend)

    with pytest.raises(VectorDimensionMismatchError):
        await backend.query(_near([1.0, 0.0]))
    with pytest.raises(VectorError, match="non-zero norm"):
        await backend.query(_near([0.0, 0.0, 0.0]))
    with pytest.raises(VectorError, match="no bound model"):
        await backend.query(VectorQuery())


async def test_full_text_search_finds_any_word_and_ranks_by_relevance(backend: Any) -> None:
    await _notes(backend)
    search = VectorQuery.from_model(Note).fts("RED apple", field="text")

    results = (await backend.query(search)).results

    assert results[0].id == "a" and {result.id for result in results} == {"a", "b", "d"}
    assert all(0.0 <= result.score < 1.0 for result in results)
    assert [result.score for result in results] == sorted(
        (result.score for result in results), reverse=True
    )
    assert {(result.metric, result.score_kind) for result in results} == {("bm25", "fts_relevance")}
    assert await _ids(backend, search.where({"kind": "mail"})) == ["b"]
    assert await _ids(backend, VectorQuery.from_model(Note).fts("nothing")) == []


async def test_hybrid_search_fuses_both_rankings_by_reciprocal_rank(backend: Any) -> None:
    await _notes(backend)
    query = (
        VectorQuery.from_model(Note)
        .fts("pear", field="text")
        .hybrid(vector=[1.0, 0.2, 0.0])
        .limit(3)
    )

    results = (await backend.query(query)).results

    assert [result.id for result in results] == ["c", "b", "a"]
    assert [result.raw_score for result in results] == pytest.approx(
        [1 / 61 + 1 / 63, 1 / 61, 1 / 62]
    )
    assert {(result.metric, result.score_kind) for result in results} == {
        ("rrf", "hybrid_relevance")
    }


async def test_a_scan_reads_one_snapshot_while_writes_continue(backend: Any) -> None:
    sync = await _notes(backend)

    first = await _scan(backend, fields=["id", "kind"])
    await sync.add_all([_note("a", [0.0, 1.0, 0.0], kind="new"), _note("e", [1.0, 0.0, 0.0])])
    await backend.delete_vectors("contract_notes", ["c", "d"])
    second = await _scan(
        backend, fields=["id", "kind"], cursor=first.next_cursor, snapshot=first.snapshot
    )

    assert second.next_cursor is None and second.snapshot == first.snapshot
    assert sorted((item["id"], item["kind"]) for item in [*first.items, *second.items]) == [
        ("a", "doc"),
        ("b", "mail"),
        ("c", "doc"),
        ("d", "code"),
    ]
    now = await _scan(backend, page_size=10)
    assert sorted(item["id"] for item in now.items) == ["a", "b", "e"]


async def test_a_scan_on_a_removed_snapshot_is_a_typed_error(provider: Any, backend: Any) -> None:
    sync = await _notes(backend)
    first = await _scan(backend)
    await sync.add(_note("a", [0.0, 1.0, 0.0]))

    # LanceDB warns about the readers that this test is about.
    lance = isinstance(provider, LanceDB)
    with pytest.warns(UserWarning, match="removes every version") if lance else nullcontext():
        await backend.optimize_index("contract_notes", cleanup_older_than=timedelta(0))

    with pytest.raises(VectorError, match="Vector scan snapshot is unavailable"):
        await _scan(backend, cursor=first.next_cursor, snapshot=first.snapshot)
    assert len((await _scan(backend, page_size=10)).items) == 4


async def test_a_scan_cursor_continues_only_its_own_scan(backend: Any) -> None:
    await _notes(backend)
    page = await _scan(backend)
    resume = {"cursor": page.next_cursor, "snapshot": page.snapshot}

    for changed, message in (
        ({**resume, "filters": {"kind": "doc"}}, "requested scan"),
        ({**resume, "snapshot": "other"}, "requested snapshot"),
        ({**resume, "cursor": "broken"}, "Invalid vector scan cursor"),
        ({"snapshot": page.snapshot}, "requires a continuation cursor"),
    ):
        with pytest.raises(VectorError, match=message):
            await _scan(backend, **changed)
    with pytest.raises(ValueError, match="positive integer"):
        await _scan(backend, page_size=0)


async def test_a_scan_without_fields_returns_whole_rows(backend: Any) -> None:
    await _notes(backend)

    page = await _scan(backend, filters={"note_id": "b"}, fields=[])

    [row] = page.items
    assert list(row.pop("vector")) == pytest.approx([0.9, 0.1, 0.0])
    assert row == {
        "id": "b",
        "note_id": "b",
        "path": "docs/ab1",
        "kind": "mail",
        "rank": 2,
        "weight": 0.5,
        "pinned": False,
        "text": "green apple",
    }


async def test_filter_indexes_keep_their_kind_and_can_change_it(backend: Any) -> None:
    await _notes(backend)

    await backend.ensure_filter_indexes("contract_notes", {"path": "btree", "kind": "btree"})
    with pytest.raises(VectorError, match="not a filter index"):
        await backend.ensure_filter_indexes("contract_notes", {"text": "btree"})
    with pytest.raises(ValueError, match="'btree' or 'bitmap'"):
        await backend.ensure_filter_indexes("contract_notes", {"path": "hash"})

    assert await _ids(backend, _near().where({"kind": "mail"})) == ["b"]


async def test_a_tenant_reads_and_deletes_only_its_rows(backend: Any) -> None:
    with Vectors.use(backend):
        for team in ("red", "blue"):
            with tenant_scope(team):
                await Vectors.add(TenantNote(id="1", note_id="1", vector=[1.0, 0.0]))
        with tenant_scope("red"):
            found = await Vectors.resource(TenantNote).query(query_vector=[1.0, 0.0]).search()
            assert [(result.id, result.metadata["team"]) for result in found.results] == [
                ("1", "red")
            ]
            assert await Vectors.delete(TenantNote, ["1"]) == 1
    page = await _scan(backend, "contract_tenant_notes", fields=["team"])
    assert page.items == [{"team": "blue"}]


async def test_an_index_of_another_embedding_needs_a_rebuild(backend: Any) -> None:
    def runtime(prefix: str) -> EmbeddingRuntime:
        return EmbeddingRuntime(
            {"semantic": DeterministicEmbedder(dimensions=3, document_prefix=prefix)}
        )

    note = EmbeddedNote(id="1", note_id="1", text="hello")
    await VectorSync(backend, runtime("one")).add(note)
    changed = VectorSync(backend, runtime("two"))

    with pytest.raises(VectorRebuildRequiredError):
        await changed.require_query_compatible(EmbeddedNote)

    from stackemic.vectors.rebuild import rebuild_index

    assert (await rebuild_index(changed, EmbeddedNote, page_size=10)).rows == 1
    await changed.require_query_compatible(EmbeddedNote)
    assert [info.name for info in await backend.list_indexes()] == ["contract_embedded_notes"]
