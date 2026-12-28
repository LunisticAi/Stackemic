# Add vector retrieval

Vector retrieval finds rows by meaning instead of exact field values. An **embedding** turns text into
a fixed-length list of numbers, and a search returns the stored lists that are closest to the query.



| You need | Use |
| --- | --- |
| Search the text of SQL rows, one vector per row | `Embedded` columns |
| Chunks, your own vectors, or rows without a SQL table | A `VectorModel` |



Rows and queries go through the same embedding:

```text
text ──▶ embedding ──▶ vector index ◀── embedding ◀── query
                            │
                            ▼
                     ids and scores ──▶ your SQL rows
```

## Search SQL rows by meaning

Wrap a column in `Embedded(..., "semantic")`. Stackemic embeds each committed row, keeps one vector per
row, and `.records()` returns the matching SQL rows.

~~~python title="app.py"
import time

from stackemic import POST, BaseModel, Session, Stack, Stackemic, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient
from stackemic.vectors import Embedded

class Document(Stack(BaseModel)):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")
    body: Mapped[str] = Embedded(mapped_column(String), "semantic")

    @POST("add")
    def add_document(self, title: str, body: str = ""):
        document = Document(title=title, body=body)
        Session.add(document)  # the vector follows after the commit
        Session.flush()
        return {"id": document.id}

    @POST("search")
    async def search(self, query: str):
        matches = await Vectors.resource(Document).query(query=query).limit(5).records()
        return [{"id": m.record.id, "title": m.record.title, "score": round(m.score, 3)} for m in matches]

api = Stackemic(
    "docs",
    stacks=[Document],
    database=SQLite("documents.db"),
    jobs={},  # vector sync is a durable job (file-backed SQLite)
    vectors=LanceDB(uri=".lancedb"),
    embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
    schema_management={"mode": "bootstrap"},
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)

if __name__ == "__main__":
    with LifespanTestClient(api.app) as client:
        print(client.post("/documents/add", json={"title": "guide"}).json())
        print(client.post("/documents/add", json={"title": "recipe"}).json())
        time.sleep(2)  # let the job write the vectors
        for match in client.post("/documents/search", json={"query": "guide"}).json():
            print(match)
~~~

Install and run:

```bash
uv add stackemic stackemic-lancedb
uv run python app.py
```

```text
{'id': 1}
{'id': 2}
{'id': 1, 'title': 'guide', 'score': 0.766}
{'id': 2, 'title': 'recipe', 'score': 0.755}
```

`DeterministicEmbedder` proves the wiring, not the meaning. For a real provider, see
[Embed text](18-embeddings.md).

The write path of an `Embedded` column:

```text
Session write ──▶ one SQL transaction: row + embedded_index_sync job
after commit  ──▶ job worker embeds the row ──▶ upsert into the index
row deleted   ──▶ its vector is deleted
```

A durable job embeds the row after the commit. A deleted row loses its vector.



| Option | Effect |
| --- | --- |
| `Embedded(column, "semantic")` | The embedding, and the index name |
| `Embedded(column, "semantic", index="title")` | A separate index. Pass `index="title"` to `Vectors` calls when the model has several |
| Several columns with one index | Joined in table order with a blank line |
| `__embedded__ = {"semantic": {"text": lambda row: f"# {row.title}"}}` | Your function composes the text |



- The index is named `<table>__<index>`. The model needs exactly one primary-key column.
- An unchanged text is not embedded again.
- Only writes through `Session` in an endpoint or a job are tracked.

Repair the index after raw SQL or a write from another process. Run it inside an endpoint or a job:

```python
await Vectors.backfill(Document)
# one of two rows changed by raw SQL: BackfillResult(embedded=1, unchanged=1, deleted=0)
```

Backfill embeds rows that are missing or changed, and removes vectors without a row, for every tenant.
The tenant of a row cannot change through `Session` (`PermissionError`). Backfill repairs a tenant
changed by raw SQL.

## Write your own vector rows

A `VectorModel` holds rows that live only in the vector backend. Use it to split a text into chunks.

~~~python title="chunks.py"
from typing import Literal

from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient
from stackemic.vectors import Embed, Key, Revision, Scope, Vector, VectorModel

class DocumentChunk(VectorModel):
    __tablename__ = "document_chunks"
    __source__ = "Document"
    __source_ids__ = ["document_id"]
    __vector__ = {"fts": {"field": "text"}}  # enables keyword and hybrid search

    id: Key[str]  # the upsert key
    document_id: int
    source_id: str
    workspace_id: Scope[str]  # one reconcile partition
    revision: Revision[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]

    @POST
    async def index(self, id, document_id, source_id, workspace_id, revision, text, vector):
        await Vectors.add(DocumentChunk(
            id=id, document_id=document_id, source_id=source_id, text=text,
            vector=vector, workspace_id=workspace_id, revision=revision,
        ))
        return {"id": id, "source_id": source_id}

    @GET
    async def search(self, query_vector: list[float], limit: int = 10):
        return await Vectors.query(DocumentChunk).semantic(query_vector).limit(limit).sources()

    @POST
    async def reconcile(self, revision: str):
        row = DocumentChunk(
            id="catalog-guide", document_id=1, source_id="guide", workspace_id="catalog",
            revision=revision, text="guide", vector=[1.0, 0.0, 0.0],
        )
        return await Vectors.reconcile(
            DocumentChunk, scope={"workspace_id": "catalog"}, revision=revision, rows=[row]
        )

class Document(Stack(BaseModel, DocumentChunk)):  # publishes the chunk endpoints too
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))

    @POST("index")
    async def add_document(self, title: str):
        row = Document(title=title)
        Session.add(row)
        await Session.aflush()
        return {"id": row.id, "indexed": False}

    @GET
    async def search(self, query_vector: list[float], limit: int = 10):
        return await DocumentChunk.search(self, query_vector=query_vector, limit=limit)

    @POST
    async def reconcile(self, revision: str):
        return await DocumentChunk.reconcile(self, revision=revision)

api = Stackemic(
    "documents",
    stacks=[Document],
    database=SQLite("chunks.db"),
    vectors=LanceDB(uri=".lancedb-chunks"),
    embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
    schema_management={"mode": "bootstrap"},
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)

if __name__ == "__main__":
    with LifespanTestClient(api.app):
        stack = api.stack(Document)
        doc = stack.add_document(title="guide")
        for key, vector in [("guide", [1.0, 0.0, 0.0]), ("stale", [0.0, 1.0, 0.0])]:
            stack.document_chunk_index(
                id=key, document_id=doc["id"], source_id=key, workspace_id="catalog",
                revision="r1", text=key, vector=vector,
            )
        hit = stack.search(query_vector=[1.0, 0.0, 0.0]).results[0]
        print(hit.metadata["source_id"], hit.score, hit.score_kind, hit.metric)
        print(stack.reconcile(revision="r2"))
~~~

```bash
uv run python chunks.py
```

```text
guide 1.0 cosine_similarity cosine
ReconcileResult(revision='r2', upserted=1, deleted=2, unchanged=False)
```

`reconcile` replaces one scope with a new revision. It writes the new rows first and deletes the old
ones after, so a failed write keeps the old rows. SQL and vectors are two stores, with no common
transaction.

Leave `vector` out of `Vectors.add(...)` and Stackemic embeds the `Embed` field.

A `reconcile` with the same keys and the same revision writes nothing: `unchanged=True`.

Over HTTP the routes are `/documents/index`, `/documents/search`, `/documents/reconcile`, and
`/document_chunks/index`, `/document_chunks/search`, `/document_chunks/reconcile`.

## Search, filter, and read the rows

Add this to `Document` in `chunks.py`, and print `stack.tour()` before the `reconcile` line:

```python
    @GET
    async def tour(self):
        chunks = Vectors.resource(DocumentChunk).where(workspace_id="catalog")
        near = [1.0, 0.0, 0.0]
        hits = await chunks.query(query_vector=near).limit(2).search()
        groups = await chunks.limit(1).search_many(vectors=[near, [0.0, 1.0, 0.0]])
        query = Vectors.query(DocumentChunk)
        keyword = await query.fts("guide").sources()
        both = await query.semantic(near).hybrid(fts_query="guide").sources()
        return {
            "semantic": [r.id for r in hits.results],
            "batch": [[r.id for r in group.results] for group in groups],
            "keyword": [(r.id, r.score_kind) for r in keyword.results],
            "hybrid": [(r.id, r.score_kind) for r in both.results],
            "all_rows": [row.id for row in await chunks.export()],
        }
```

```text
{'semantic': ['guide', 'stale'],
 'batch': [['guide'], ['stale']],
 'keyword': [('guide', 'fts_relevance')],
 'hybrid': [('guide', 'hybrid_relevance'), ('stale', 'hybrid_relevance')],
 'all_rows': ['guide', 'stale']}
```

`.tenant`, `search_many`, and the scans need `Vectors.resource(M)`. Group n of `search_many`
belongs to input n.



| Call | Does |
| --- | --- |
| `Vectors.query(M).semantic(vec)`, `.fts(text)`, `.fuzzy(text)`, `.hybrid(vec, text)` | Picks the search mode |
| `.sources()`, `.rows()`, `.all()`, `.first()`, `.to_pandas()` | Runs it: results, dicts, models, one model, DataFrame |
| `Vectors.resource(M).query(query=text, query_vector=vec)` | Text is embedded. With an `fts` field the search is hybrid |
| `.fuzzy(text)`, `.search()`, `.rows()`, `.records()` | Fuzzy mode, then run. `.records()` is for `Embedded` columns |
| `.where(kind="doc")`, `.where_any({...}, {...})`, `.limit(n)`, `.select([...])` | Filter, OR filter, result count, fields |
| `.tenant(value)` | Filters a `Tenant[...]` model |
| `search_many(texts=... or vectors=...)` | One semantic batch with shared filters |
| `scan(page_size, cursor, snapshot)`, `iter_rows()`, `export()` | Reads all rows from one stable snapshot |



- Filter suffixes: `__eq`, `__ne`, `__in`, `__gt`, `__gte`, `__lt`, `__lte`, `__prefix`,
  `__contains`, `__isnull`. Example: `.where(source_id__in=["guide"])`.
- `SearchResult` holds `id`, `score` (higher is better), `raw_score`, `metric`, `score_kind`, `metadata`.
- Apply a cosine threshold only when `score_kind` is `cosine_similarity`.

## Change and maintain an index



| Call | Does |
| --- | --- |
| `await Vectors.add(row)`, `add_all(rows)` | Inserts or replaces by `Key`. Returns the count |
| `await Vectors.delete(M, ids)` or `delete(row)` | Deletes. Returns the count |
| `await Vectors.reconcile(M, scope=, revision=, rows=)` | Needs `Key`, `Scope`, and `Revision` fields |
| `await Vectors.optimize(M, cleanup_older_than=None)` | Compacts and indexes new rows |
| `await Vectors.rebuild(M, page_size=500)` | Re-embeds after an embedding change. Resumes after a crash |
| `await Vectors.backfill(M, page_size=500)` | Repairs an `Embedded` index |
| `await Vectors.sync.reindex(M)` | Drops the index and creates it empty. Refused for tenant models |



- `optimize` removes table versions older than `cleanup_older_than`. Default: 7 days on LanceDB,
  1 hour on SQLite vectors.
- Run `rebuild` outside a tenant request. A tenant request cannot `optimize` a tenant model.

For HTTP routes that search, reindex, and delete an index, add the `VectorEndpoints` mixin:
[Vector Search](../10-reference/15-vector-search.md). The reindex and delete routes need the `admin`
permission.

## Index the fields you filter on

A filtered search reads every vector unless the field has an index. Declare one in the model, for each
field that searches filter on:

```python
class DocumentChunk(VectorModel):
    __tablename__ = "document_chunks"
    __vector__ = {"filter_indexes": {"workspace_id": "bitmap", "generation": "btree"}}

    id: Key[str]
    workspace_id: Tenant[str]
    generation: int
    vector: Vector[384]
# Vectors.query(DocumentChunk).semantic(vec).where(generation__gt=3)  (inside a tenant request)
```

Use `"bitmap"` for a field with few values, and `"btree"` for many values or ranges. Every
`__vector__` key is in [Vector Search](../10-reference/15-vector-search.md).

- A filter index takes a `str`, `int`, `float`, or `bool` field.
- Filter indexes are built when the table is prepared, and by `optimize`, `reindex`, and a rebuild that
  re-embeds.
- Rows written later are still found, without the index until the next `optimize`.
- Adding a filter index keeps the rows. Another kind on the field replaces the index.

## Choose a backend

Set it once, in `Stackemic(vectors=...)`. A model never names one.
[LanceDB](../08-adapters/07-lancedb.md) supports every search mode.
[SQLite vectors](../08-adapters/09-sqlite-vectors.md) has no fuzzy search, and compares the two.

## Vectors on a node network

With `network=` and `vectors=`, set `__network__ = "multi_writer"` on a `VectorModel`, use `Network(scopes={DocumentChunk: "multi_writer"})`,
or `Network(scope="network")`. Other indexes stay local. `"owner"` is not valid for a vector index.

```text
node A: Vectors.add ──▶ _stackemic_vectors row ──replicates──▶ node B
        local index                                            local index
```



| Topic | Behavior |
| --- | --- |
| Embedding | The writing node computes it. Other nodes install the stored vector |
| Writes | Any node adds or deletes. The last writer wins |
| Search | Reads the local index only, so it needs no network |
| Tenant delete | Deletes only rows of the current tenant and returns the count |
| Open write transaction | `NetworkTransactionError`: write vectors before the SQL rows, or after the commit |
| Failed install | Retried with a wait that doubles from `sync_interval_seconds` to 30 s |
| Node start | Shares local vectors that have no row, and repairs an index of the wrong size |
| Size | One vector row must be under `max_message_bytes` less 16 KiB. Every node holds every vector |



## Fix vector errors



| You see | Why | Do this |
| --- | --- | --- |
| `VectorRebuildRequiredError` (409): `... Run Vectors.rebuild(...)` | Provider, model, revision, dimensions, prefix, normalization, or `max_tokens` changed | `await Vectors.rebuild(M)`. For `Embedded`, pass the SQL model |
| `VectorCompatibilityError` (409) on a write: `... schema fingerprint mismatch` | The embedding changed | `await Vectors.rebuild(M)` |
| The same, or `... index metric mismatch`, with the same embedding | Metric, fields, or vector field changed. `rebuild` does nothing | `await Vectors.sync.reindex(M)`, then write the rows again |
| `VectorDimensionMismatchError` (422): `expected 3, got 1` | Wrong vector length | Send the declared length |
| `TypeError` at start: `declares 4 dimensions, but its vector field is Vector[3]` | Embedder and model differ | Make them equal |
| `VectorError`: `... finite numbers` | NaN or infinity in a vector | Send finite values |
| `VectorError`: `Invalid vector scan cursor` | The cursor was changed | Pass `next_cursor` and `snapshot` as returned |
| `VectorError`: `Vector scan snapshot is unavailable` | `optimize` removed the version | Keep `cleanup_older_than` longer than a scan |
| `VectorIndexNotFoundError` (404) | Nothing was written yet, or LanceDB still creates the index | Write a row, or retry |
| `VectorSearchError` (500): `... has no full-text index` | SQLite backend without `__vector__["fts"]` | Declare `fts` |
| `ValueError: ... INVERTED index` | LanceDB hybrid without `fts`. Fuzzy returns nothing | Declare `fts` |
| `VectorSearchModeError` (422) | Fuzzy on SQLite | Use `.fts()` or LanceDB |
| `VectorModelMetaError`: `__vector__['backend'] does not select a backend` | Backend named in the model | Use `Stackemic(vectors=...)` |
| `VectorError`: `... require a trusted tenant context` | Tenant model used outside a tenant request | Call it in an authenticated tenant request |
| `TypeError` at start: `has Embedded columns; pass Stackemic(..., vectors=...)` or `jobs=` | Missing setting | Pass it |



Test with known vectors: assert source IDs and `score_kind`. Wait for the job before you search
`Embedded` rows.

## Next steps

Read [Vector Search](../10-reference/15-vector-search.md) for every retrieval contract and
[Embed text](18-embeddings.md) for providers. See also
[Factories and Artefacts](../05-composition/05-factories.md) (`stackemic-dynamic-stacks`),
[Application Architecture](../05-composition/09-app-architecture.md) (`stackemic-app-architecture`), and
[Production](../09-operate/03-production.md) (`stackemic-production`).
