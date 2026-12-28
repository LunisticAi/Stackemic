# LanceDB

## Purpose and ownership

`LanceDB` stores the vectors of your application and searches them by meaning, by words, and with typos. Use it for large indexes and for fuzzy search. For an exact search in one SQLite file, use [SQLite vectors](09-sqlite-vectors.md), which also compares the two.

Models and queries do not depend on the backend: see [Add vector retrieval](../06-capabilities/04-vectors.md).

## Install

```bash
uv add stackemic-lancedb
```

## Configure

Pass `vectors=LanceDB(...)` and named embeddings to `Stackemic`. This application indexes notes, searches by meaning, and finds a word with a typo. `DeterministicEmbedder` works offline; for real models see [Embed text](../06-capabilities/18-embeddings.md).

```python title="app.py"
from typing import Literal

from stackemic import GET, POST, Embeddings, Stack, Stackemic, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import Embed, Key, Vector, VectorModel

class Note(VectorModel):
    __tablename__ = "notes"
    __vector__ = {
        "metric": "cosine",
        "fts": {"field": "text"},
        "filter_indexes": {"kind": "btree"},
    }

    id: Key[str]
    kind: str
    text: Embed[Literal["semantic"]]
    vector: Vector[3] | None = None

    @POST("index")
    async def index(self, id, kind, text):
        await Vectors.add(Note(id=id, kind=kind, text=text))
        return {"id": id}

    @GET("search")
    async def search(self, query: str, limit: int = 3):
        vector = await Embeddings("semantic").query(query)
        found = await Vectors.query(Note).semantic(vector).limit(limit).sources()
        return [
            {"id": hit.id, "score": round(hit.score, 3), "score_kind": hit.score_kind}
            for hit in found.results
        ]

    @GET("typo")
    async def typo(self, query: str):
        rows = await Vectors.query(Note).fuzzy(query).rows()
        return [row["id"] for row in rows]

api = Stackemic(
    "lancedb-demo",
    stacks=[Stack(Note)],
    database=SQLite(":memory:"),
    vectors=LanceDB(uri=".lancedb"),
    embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

## Delete and compact

LanceDB keeps each table version for seven days, and many small deletes make every open of the table slower. Delete a batch with one call, then compact.

Add to `Note`, with `from datetime import timedelta` at the top of `app.py`:

```python
    @POST("forget")
    async def forget(self, ids: list[str]):
        deleted = await Vectors.delete(Note, ids=ids)
        await Vectors.optimize(Note, cleanup_older_than=timedelta(days=1))
        return {"deleted": deleted}
```

With the notes of the `verify.py` below indexed:

```text
POST /api/notes/forget  {"ids": ["alpha"]}
{"deleted":1}
```

`cleanup_older_than` removes the versions older than that age; without it, the age is seven days. Keep it longer than any scan or export in progress. Searches do not wait for writes, and writes to one table run one at a time.

## Verify

Save this file next to `app.py`, then run `uv run python verify.py`.

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

notes = [
    ("alpha", "storage", "LanceDB stores vectors on local disk."),
    ("beta", "routing", "Stackemic routes share one endpoint graph."),
    ("gamma", "storage", "Deterministic embeddings need no network."),
]

with LifespanTestClient(api.app) as client:
    for note_id, kind, text in notes:
        response = client.post("/api/notes/index", json={"id": note_id, "kind": kind, "text": text})
        assert response.status_code == 201, response.text

    best = client.get("/api/notes/search", params={"query": notes[1][2], "limit": 1}).json()[0]
    print(best)
    assert best == {"id": "beta", "score": 1.0, "score_kind": "cosine_similarity"}, best

    typo = client.get("/api/notes/typo", params={"query": "netwok"}).json()
    print(typo)
    assert typo == ["gamma"], typo
print("lancedb vector search verified")
```

```text
{'id': 'beta', 'score': 1.0, 'score_kind': 'cosine_similarity'}
['gamma']
lancedb vector search verified
```

The deterministic embedder hashes text, so only identical text scores `1.0`. It does not measure search quality.

## Search by words, both ways, or in a batch

Add to `Note`:

```python
    @GET("words")
    async def words(self, query: str):
        rows = await Vectors.query(Note).fts(query, field="text").rows()
        return [row["id"] for row in rows]

    @GET("both")
    async def both(self, query: str, kind: str):
        found = await Vectors.resource(Note).query(query=query).where(kind=kind).search()
        ids = [hit.id for hit in found.results]
        return {"ids": ids, "score_kind": found.results[0].score_kind}

    @GET("batch")
    async def batch(self):
        groups = await Vectors.resource(Note).limit(1).search_many(texts=["disk", "network"])
        return [[hit.id for hit in group.results] for group in groups]
```

With the three notes of `verify.py` indexed:

```text
GET /api/notes/words?query=disk
["alpha"]

GET /api/notes/both?query=network&kind=storage
{"ids":["gamma","alpha"],"score_kind":"hybrid_relevance"}

GET /api/notes/batch
[["beta"],["beta"]]
```



| Call | Search | `score_kind` | `metric` | `raw_score` |
| --- | --- | --- | --- | --- |
| `Vectors.query(Model).semantic(vector)` | Meaning | `cosine_similarity`, `l2_relevance`, or `dot_relevance` | `cosine`, `l2`, `dot` | Distance |
| `.fts(text)` | Words (BM25) | `fts_relevance` | `bm25` | BM25 score |
| `.fuzzy(text)` | Words with typos (edit distance) | `fts_relevance` | `bm25` | BM25 score |
| `resource.query(query=text)`, model with `fts` | Meaning and words (hybrid) | `hybrid_relevance` | `rrf` | Rank fusion score |



A resource query with `query_vector` only, or on a model without `fts`, searches by meaning. `.sources()` and `.search()` return these score fields. `.rows()` returns the stored fields with `id` and `score`. The score rules, scan, and export are in [Vector Search](../10-reference/15-vector-search.md).

## Configure full-text search

`__vector__["fts"]` names the text field. The first write creates the full-text index, and a search sees a row as soon as its write returns.

```python
    __vector__ = {
        "fts": {"field": "text", "fuzziness": 1, "max_expansions": 50, "index": {"stem": False}},
    }
```

The `fuzziness` (`1` or `2`), `max_expansions`, and `index` keys and their defaults are in [Vector Search](../10-reference/15-vector-search.md). LanceDB passes `index` to `create_fts_index`.

`.fuzzy(...)` also takes `field`, `fuzziness`, and `max_expansions` for one query. Each `Vectors.add(...)` optimizes the table of a model with `fts`, so load many rows with one `Vectors.add_all(...)`.

## Filter a search

`__vector__["filter_indexes"]` creates a LanceDB scalar index `<field>_idx` (`"btree"` or `"bitmap"`), so a filtered search reads only the selected rows. The `.where(...)` operators are the same on every backend: [Vector Search](../10-reference/15-vector-search.md).

```python
rows = await Vectors.query(Note).semantic(vector).where(kind="storage").rows()  # in search
```

Raw LanceDB SQL is not accepted. For tenant isolation and reconciliation, see `Tenant[...]`, `Scope[...]`, and `Revision[...]` in [Add vector retrieval](../06-capabilities/04-vectors.md).

## Set the backend options

```python
vectors = LanceDB(uri="s3://my-bucket/vectors", region="eu-west-1", required=True)
```



| Option | Default | Effect |
| --- | --- | --- |
| `uri` | `<data>/_stackemic/lancedb` | A folder, or `db://`, `s3://`, `gs://`, `az://`. `<data>` is the `data` location ([Files](../06-capabilities/16-files.md)). |
| `api_key` | `None` | Passed to `lancedb.connect` for a remote database. |
| `region` | `None` | Passed to `lancedb.connect` for a remote database. |
| `table_prefix` | `""` | Put before every table name. |
| `upsert_chunk_size` | `1000` | Rows in one Arrow batch of an upsert. A positive integer. |
| `delete_chunk_size` | `10000` | IDs in one delete commit. A positive integer. |
| `enabled` | `True` | `False` starts the application without vectors. |
| `required` | `False` | `True` makes the application unready (`lancedb_unavailable`) when the database does not connect. |
| `index_options` | `{}` | Recorded in the configuration only. It does not change any index. |



## Limits and failure behavior

### Errors

These errors are specific to LanceDB or common at first use. The errors of every backend are in [Vector Search](../10-reference/15-vector-search.md).



| You see | Why | Do this |
| --- | --- | --- |
| `vector_index_not_found` (404): `Vector index 'notes' not found` | No write made the table yet, or LanceDB still creates it. | Write a row, or retry. |
| `Index 'text_idx' exists but is not a filter index for field 'text'` | `filter_indexes` names the `fts` field. | Filter on another field. |
| `Delete filters must not name the identity field 'id'` | A backend delete filters on the key. | Pass keys in `ids`. |
| `Unsupported LanceDB filter operator: $like` (500) | A `$` operator that the table above does not have. | Use a listed operator. |
| `Vector batch result contains invalid query_index` (500) | `search_many` got exactly one input. | Pass two or more, or search once. |



## Related guides

- [Add vector retrieval](../06-capabilities/04-vectors.md): models, writes, and reconciliation.
- [Factories and Artefacts](../05-composition/05-factories.md): generate vector tables with `Artefact(VectorModel)`; the same `LanceDB` backend stores them.
