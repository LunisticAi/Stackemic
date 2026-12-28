# Vector Search

The vector contract for every backend: retrieval models, writes, searches, filters, and scores.
Use it to look up a method, an option, or an error.
The walkthrough is [Add vector retrieval](../06-capabilities/04-vectors.md).

## Index rows and search them

This application searches rows by meaning with [SQLite vectors](../08-adapters/09-sqlite-vectors.md).

```python title="app.py"
from typing import Literal

from stackemic import GET, POST, Stack, Stackemic, Vectors
from stackemic.adapters.sqlite_vectors import SQLiteVectors
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import Embed, Key, Vector, VectorModel

class DocumentChunk(VectorModel):
    __tablename__ = "document_chunks"
    __vector__ = {"fts": {"field": "text"}}

    id: Key[str]
    source_id: str
    text: Embed[Literal["semantic"]]
    vector: Vector[3]

    @POST
    async def index(self, id: str, source_id: str, text: str, vector: list[float]):
        await Vectors.add(
            DocumentChunk(id=id, source_id=source_id, text=text, vector=vector)
        )
        return {"id": id}

    @GET
    async def similar(self, query_vector: list[float], limit: int = 10):
        query = Vectors.query(DocumentChunk).semantic(query_vector)
        return await query.limit(limit).sources()

api = Stackemic(
    "search-demo",
    stacks=[Stack(DocumentChunk)],
    database=SQLite(":memory:"),
    vectors=SQLiteVectors(path="vectors.db"),  # pass path= by name
    embeddings={"semantic": DeterministicEmbedder(dimensions=3)},  # for tests
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
```

```python title="run.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import api

with LifespanTestClient(api.app) as client:
    for key, source, text, vector in [
        ("1", "guide", "install the framework", [1, 0, 0]),
        ("2", "blog", "release notes", [0, 1, 0]),
    ]:
        body = {"id": key, "source_id": source, "text": text, "vector": vector}
        print(client.post("/document_chunks/index", json=body).json())
    params = {"query_vector": [0.9, 0.1, 0], "limit": 1}
    for hit in client.get("/document_chunks/similar", params=params).json()["results"]:
        print(hit["id"], hit["score"], hit["score_kind"])
```

`uv run python run.py` prints these lines after the startup report:

```text
{'id': '1'}
{'id': '2'}
1 0.9938837341719244 cosine_similarity
```

Source rows stay in SQL tables behind `Session`. Retrieval rows live in the vector backend, behind `Vectors`.

```text
request ─▶ endpoint ─┬─▶ Session ─▶ SQL database     Stack(BaseModel)
                     └─▶ Vectors ─▶ vector backend   VectorModel
```

The later examples add methods to `DocumentChunk`, and start from the two rows of `run.py`. Use `Vectors` inside endpoints.

## Declare a retrieval model

A `VectorModel` needs `__tablename__` and exactly one `Vector[dimensions]` field. Annotations give the other fields their roles.



| Annotation | Role |
| --- | --- |
| `Key[str]` | The upsert key. Name this field `id`: search results take their `id` from it |
| `Vector[3]` | The vector column and its fixed size. A new size needs a new index |
| `Embed[Literal["semantic"]]` | Text that `embeddings["semantic"]` turns into the vector when you give no vector |
| `Tenant[str]` | Restricts rows to the authenticated tenant |
| `Scope[str]` | The partition that `reconcile` replaces |
| `Revision[str]` | The version of the source data |





| Class attribute | Values | Default | Effect |
| --- | --- | --- | --- |
| `__tablename__` | String | Required | Index name. Takes `{main}`, `{primary}`, `{primary_table}`, `{primary_name}` in composed models |
| `__source__` | Model name or dotted path | `None` | Names the SQL source model. Requires `__source_ids__` |
| `__source_ids__` | List of field names | `None` | Fields that point to the source row |
| `__vector__` | Dict, keys below | `None` | Metric, full-text index, filter indexes |





| `__vector__` key | Values | Default | Effect |
| --- | --- | --- | --- |
| `metric` | `"cosine"`, `"l2"`, `"dot"` | `"cosine"` | Distance of semantic search |
| `fts["field"]` | A `str` field | Required in `fts` | The full-text column |
| `fts["fuzziness"]` | `1`, `2` | `1` | Edits that `fuzzy` accepts |
| `fts["max_expansions"]` | Positive integer | `50` | Terms that `fuzzy` may expand to |
| `fts["index"]` | Dict of backend tokenizer options | `{"stem": False}` | `stem=True` rules out fuzzy search |
| `filter_indexes` | `{field: "btree" or "bitmap"}` | None | Scalar index on a filtered field |



`Stackemic(..., vectors=...)` chooses the backend: a `backend` key raises `VectorModelMetaError`. Flat `__vector__["fts_field"]` metadata is not supported. When to add a filter index: [Add vector retrieval](../06-capabilities/04-vectors.md).

Do not declare a plain field as `str | None`: a write that gives it a value fails with `contain undeclared fields`. Give it a type such as `str`.

An endpoint parameter with the name of a model field must have the type of that field. You can also leave it unannotated, or declare it `T | None = None`.

## Write, delete, and compact rows



| Call | Returns | Effect |
| --- | --- | --- |
| `await Vectors.add(row)` | Count | Upserts one row. Creates the index if it is missing |
| `await Vectors.add_all(rows)` | Count | Upserts a batch. Refreshes full-text search once |
| `await Vectors.delete(Model, ids=[...])` | Rows deleted | One backend call for all IDs. `[]` deletes nothing |
| `await Vectors.delete(row)` | Rows deleted | Deletes that row |
| `await Vectors.optimize(Model, cleanup_older_than=...)` | `None` | Compacts the whole index |
| `await Vectors.sync.ensure_schema(Model)` | `None` | Creates the index, or checks that it matches |
| `await Vectors.sync.reindex(Model)` | `None` | Drops and recreates the index. Its rows are gone |
| `await Vectors.sync.health()` | Dict | `status` and `index_count`, or `detail` |



Add to `DocumentChunk` (with `from datetime import timedelta`):

```python
@POST
async def remove(self, ids: list[str]):
    deleted = await Vectors.delete(DocumentChunk, ids=ids)
    await Vectors.optimize(DocumentChunk, cleanup_older_than=timedelta(hours=1))
    return {"deleted": deleted}
```

`client.post("/document_chunks/remove", json={"ids": ["2"]}).json()` returns:

```text
{'deleted': 1}
```

`cleanup_older_than` removes old index versions, so keep it longer than any running scan. The default is seven days for LanceDB and one hour for SQLite vectors. LanceDB commit sizes are in [LanceDB](../08-adapters/07-lancedb.md).

## Choose a search mode



| Builder | Searches by | Needs |
| --- | --- | --- |
| `.semantic(vector, field=None)` | Meaning | A vector of the declared size |
| `.fts(text, field=None)` | Words | `__vector__["fts"]` |
| `.hybrid(vector=None, fts_query=None)` | Both | A vector, a text, and `__vector__["fts"]` |
| `.fuzzy(text, field=None, fuzziness=None, max_expansions=None)` | Words with typos | An unstemmed `__vector__["fts"]` index, and LanceDB |



Add to `DocumentChunk`:

```python
@GET
async def modes(self, q: str):
    words = Vectors.query(DocumentChunk).fts(q, field="text")
    return {
        "words": await words.rows(),
        "both": await words.hybrid(vector=[0.9, 0.1, 0]).rows(),
    }
```

For `?q=release`:

```json
{"words": [{"source_id": "blog", "text": "release notes", "id": "2", "score": 1.089107724734161e-06}],
 "both": [{"source_id": "blog", "text": "release notes", "id": "2", "score": 0.03149807938540333},
          {"source_id": "guide", "text": "install the framework", "id": "1", "score": 0.016129032258064516}]}
```

For typos, use LanceDB and turn stemming off. Change these lines of `app.py`:

```python
from stackemic.adapters.lancedb import LanceDB

# in DocumentChunk
__vector__ = {
    "fts": {"field": "text", "fuzziness": 1, "index": {"stem": False}}
}

@GET
async def typo(self, q: str):
    return await Vectors.query(DocumentChunk).fuzzy(q).limit(1).rows()

# in Stackemic(...)
vectors=LanceDB(uri="lance-data"),
```

With the row `"release notes"` indexed, `?q=relese` returns:

```text
[{'source_id': 'blog', 'text': 'release notes', 'id': '2', 'score': 0.40938389151475435}]
```

## Filter and select results

Add to `DocumentChunk`:

```python
@GET
async def filtered(self):
    query = Vectors.query(DocumentChunk).semantic([0.9, 0.1, 0])
    return await (
        query.where(source_id__in=["guide", "blog"], text__ne="draft")
        .where_any({"source_id": "blog"}, {"id__gte": "2"})
        .select(["source_id"])
        .rows()
    )
```

```text
[{'source_id': 'blog', 'id': '2', 'score': 0.11043153059009714}]
```



| Filter | Matches |
| --- | --- |
| `field=value` | Equal |
| `field__eq`, `field__ne` | Equal, not equal |
| `field__in=[...]` | One of the values |
| `field__gt`, `__gte`, `__lt`, `__lte` | Comparison |
| `field__prefix="docs/"` | String start |
| `field__contains=value` | A list field that holds the value. A `VectorModel` cannot write a `list` field |
| `field__isnull=True` or `False` | Missing or present |
| `.where_any({...}, {...})` | Any one of the groups |



`.where` also takes a dict, such as `.where({"source_id": "guide"})`. Filter only on declared fields. Raw backend SQL is not accepted. A search returns at most 10 results unless you set `.limit(n)`.

## Read the results



| End the query with | Returns |
| --- | --- |
| `.sources()` | `SearchResults(results, total)` of `SearchResult` |
| `.rows()` | Dicts of the stored fields with `id` and `score` |
| `.all()` | `VectorModel` instances |
| `.first()` | One instance or `None` |
| `.to_pandas()` | A DataFrame. Needs `pandas` |



Each ending also takes an optional `backend=`, which overrides the bound backend. Return `.rows()`, `.sources()`, or your own dicts from an endpoint. Returning a `VectorModel` instance fails with `maximum recursion depth exceeded`: read its fields into a dict first.

`SearchResult` has `id`, `score`, `metadata`, `vector`, `raw_score`, `metric`, and `score_kind`. A higher `score` is better, and it is within `[-1, 1]`.



| Search | `score_kind` | `metric` | Meaning of `score` |
| --- | --- | --- | --- |
| Cosine semantic | `cosine_similarity` | `cosine` | `1 - cosine_distance` |
| L2 semantic | `l2_relevance` | `l2` | Relevance from L2 distance |
| Dot semantic | `dot_relevance` | `dot` | Relevance from dot similarity |
| FTS and fuzzy | `fts_relevance` | `bm25` | BM25 relevance |
| Hybrid | `hybrid_relevance` | `rrf` | Reciprocal rank fusion |



`raw_score` keeps the backend value. Apply a cosine threshold such as `score >= 0.60` only when `score_kind == "cosine_similarity"`.

## Search by text with a resource

`Vectors.resource(Model)` picks the mode for you and embeds query text. Add to `DocumentChunk`:

```python
@GET
async def by_text(self, q: str):
    resource = Vectors.resource(DocumentChunk).select(["text"]).limit(1)
    return await resource.query(query=q).rows()
```

For `?q=release`, a hybrid search:

```text
[{'text': 'release notes', 'id': '2', 'score': 0.031746031746031744}]
```



| `.query(...)` input | Model | Mode |
| --- | --- | --- |
| `query_vector=[...]` | Any | Semantic |
| `query="text"` | `Embed` field and `fts` | Hybrid |
| `query="text"` | `Embed` field, no `fts` | Semantic |
| `query="text"` | No `Embed` field, with `fts` | FTS |



A resource has `.query`, `.fuzzy`, `.where`, `.where_any`, `.select`, `.limit`, and `.tenant`. End it with `.rows()`, `.search()` (returns `SearchResults`), or one of the calls below.

## Search several inputs at once

`search_many` takes `texts=` or `vectors=`, one of the two. Group `n` answers input `n`. Add to `DocumentChunk`:

```python
@GET
async def batch(self):
    resource = Vectors.resource(DocumentChunk).select(["text"]).limit(1)
    groups = await resource.search_many(vectors=[[1, 0, 0], [0, 1, 0]])
    return [[hit.id for hit in group.results] for group in groups]
```

```text
[['1'], ['2']]
```

The batch is semantic only and returns one `SearchResults` per input. All inputs share the filters, fields, and limit. Texts are embedded in one call, and an empty batch returns `[]`.

## Read every row

`scan` returns a `ScanPage(items, next_cursor, snapshot)`. `items` are model instances. Add to `DocumentChunk`:

```python
@GET
async def pages(self):
    resource = Vectors.resource(DocumentChunk)
    first = await resource.scan(page_size=1)
    second = await resource.scan(
        page_size=1, cursor=first.next_cursor, snapshot=first.snapshot
    )
    everything = [row.id async for row in resource.iter_rows()]
    return {
        "pages": [[r.id for r in first.items], [r.id for r in second.items]],
        "next": second.next_cursor,
        "all": everything,
        "exported": len(await resource.export()),
    }
```

```text
{'pages': [['1'], ['2']], 'next': None, 'all': ['1', '2'], 'exported': 2}
```



| Call | Returns | Use it |
| --- | --- | --- |
| `scan(page_size=1000, cursor=None, snapshot=None)` | One `ScanPage` | To page across requests |
| `iter_rows(page_size=1000)` | Async iterator | To process rows without holding all of them |
| `export(page_size=1000)` | List | To hold the complete snapshot |



The first page pins a snapshot. Pass it with every cursor, with the same filters.

## Keep an index in step with a source

`reconcile` replaces one scope with a new snapshot. It needs `Key`, `Scope`, and `Revision` fields.

Add to `app.py`, with `Revision` and `Scope` imports, and add `Stack(WorkspaceChunk)` to `stacks`:

```python
class WorkspaceChunk(VectorModel):
    __tablename__ = "workspace_chunks"

    id: Key[str]
    workspace_id: Scope[str]
    source_revision: Revision[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]

    @POST
    async def sync(self, workspace_id: str, revision: str, texts: list[str]):
        rows = [
            WorkspaceChunk(
                id=f"{workspace_id}-{n}",
                workspace_id=workspace_id,
                source_revision=revision,
                text=text,
            )
            for n, text in enumerate(texts)
        ]
        return await Vectors.reconcile(
            WorkspaceChunk,
            scope={"workspace_id": workspace_id},
            revision=revision,
            rows=rows,
        )
```

Post to `/workspace_chunks/sync` with revision `r1` and two texts, again with the same body, then with `r2` and one text:

```text
{'revision': 'r1', 'upserted': 2, 'deleted': 0, 'unchanged': False}
{'revision': 'r1', 'upserted': 0, 'deleted': 0, 'unchanged': True}
{'revision': 'r2', 'upserted': 1, 'deleted': 1, 'unchanged': False}
```

The result is a `ReconcileResult`. New rows are written before stale rows are deleted, so a failed write deletes nothing.

## Join vector rows to SQL rows

Compose the model with a `Stack(...)` when one surface owns both. Add to `app.py`, import `BaseModel`, `Session`, and `Integer, Mapped, String, mapped_column` from `stackemic.schema`, and use `stacks=[Document]`:

```python
class Document(Stack(BaseModel, DocumentChunk)):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))

    @POST
    async def add_document(self, title: str):
        row = Document(title=title)
        Session.add(row)
        await Session.aflush()
        return {"id": row.id}
```

```python
async with api.app.router.lifespan_context(api.app):
    documents = api.astack(Document)
    document = await documents.add_document(title="guide")
    print(document)
    vector = [0.1, 0.2, 0.3]
    print(await documents.document_chunk_index(
        id=str(document["id"]), source_id="documents", text="guide", vector=vector
    ))
    found = await documents.document_chunk_similar(query_vector=vector, limit=1)
    print(found.results[0].id, found.results[0].score)
```

```text
{'id': 1}
{'id': '1'}
1 1.0
```

The two stores do not share a transaction. The first call commits the SQL row. If the second call fails, the row stays, so index it again from a retried job.

Inside an endpoint, call `DocumentChunk.similar(self, query_vector=..., limit=...)`.

### SQL models with `Embedded` columns

Mark SQL columns with `Embedded` to keep one vector per row. `Vectors(Model)`, `resource`, `delete`, `optimize`, `reconcile`, and `rebuild` then accept the SQL model. Pass `index=` when it has several embedded indexes.



| Call | Returns |
| --- | --- |
| `resource(Model).query(...).records()` | `RecordMatch(record, score, score_kind, metric)` per match, in result order |
| `Vectors.backfill(Model, index=None, page_size=500)` | `BackfillResult(embedded, unchanged, deleted)`. Repairs writes that bypass `Session` |



`.records()` drops a match whose SQL row is gone, and raises `VectorError` on another kind of resource. The workflow is in [Add vector retrieval](../06-capabilities/04-vectors.md).

## Isolate tenants

A `Tenant` field limits every write, search, and delete to the authenticated tenant. In this second model, `id` repeats across tenants without a clash.

```python
class ChannelVector(VectorModel):
    __tablename__ = "channel_vectors"

    id: Key[str]
    kb_id: Tenant[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]

    @POST
    async def index(self, id: str, text: str):
        await Vectors.add(ChannelVector(id=id, text=text))  # tenant is filled in
        return {"id": id}

    @GET
    async def search(self, kb_id: str, query_vector: list[float]):
        resource = Vectors.resource(ChannelVector).tenant(kb_id)
        return await resource.query(query_vector=query_vector).rows()
```

Add `Stack(ChannelVector)` to `stacks`. Import `Tenant` from `stackemic.vectors` and `tenant_scope` from `stackemic`. `tenant_scope` stands in for authentication here:

```python
chunks = api.astack(ChannelVector)
with tenant_scope("kitchen"):
    await chunks.index(id="1", text="bread")
with tenant_scope("garage"):
    await chunks.index(id="1", text="brakes")
    print(await chunks.search(kb_id="garage", query_vector=[1, 0, 0]))
    await chunks.search(kb_id="kitchen", query_vector=[1, 0, 0])
```

```text
[{'kb_id': 'garage', 'text': 'brakes', 'id': '1', 'score': -0.31067591525042104}]
VectorError: Client tenant override is forbidden
```



| Operation on a tenant model | Inside a tenant | Outside a tenant |
| --- | --- | --- |
| Write, search, `delete(Model, ids=...)` | That tenant only | `VectorError` |
| `optimize`, `rebuild` | `VectorError` | All tenants |
| `reindex` | `VectorError` | `VectorError` |



Inside a tenant, `Vectors.delete` also refuses an index name or a model without a `Tenant` field. In a knowledge-base application, use the tenant or a plain field as the KB column, not one vector index per KB.

## Add maintenance endpoints

The mixin adds three routes to a model. A model with its own `search` method must know that the mixin has one too.

```python
from stackemic.vectors.endpoints import VectorEndpoints

class DocumentChunk(VectorEndpoints, VectorModel):
    ...  # the fields above
```



| Route | Input | Access | Effect |
| --- | --- | --- | --- |
| `GET /document_chunks/search` | `query_vector`, `top_k=10`, `filters` (a JSON object) | Your default | Semantic search, returns rows |
| `POST /document_chunks/reindex` | None | `admin` | Drops and recreates the index. Its rows are gone |
| `DELETE /document_chunks/index` | None | `admin` | Deletes the index |



An anonymous `reindex` or `DELETE` answers 403 `permission_denied`. Both refuse a tenant model with `VectorError`.

## Rebuild after an embedding change

An index records the embedding that built it. With another provider, model, revision, prefix, or size, queries fail with `vector_rebuild_required`, and writes with `vector_compatibility_error`.

Add to `DocumentChunk`:

```python
@POST
async def rebuild(self):
    result = await Vectors.rebuild(DocumentChunk)
    return {"rows": result.rows, "resumed": result.resumed}
```

Then change the embedder to `DeterministicEmbedder(dimensions=3, query_prefix="query: ")`. A query, the rebuild, and the query again give:

```text
409 vector_rebuild_required
{'rows': 2, 'resumed': False}
200
```

`Vectors.rebuild(Model, index=None, page_size=500)` returns `RebuildResult(rows, resumed)`. The model needs an `Embed` field, and the call must run outside a tenant.

```text
index ──copy, embed again──▶ <index>__rebuild ──▶ new index ──▶ drop staging
```

Queries fail until it finishes. If it stops, run it again: a complete staging copy resumes with `resumed=True`. An index that already matches returns `RebuildResult(0, False)`.

`EmbeddingIdentity`, from `stackemic.embeddings`, holds provider, model, revision, dimensions, query prefix, document prefix, normalization, and truncation length.

The index schema fingerprint adds the table, fields and types, roles, source, vector field, metric, and full-text settings.

`rebuild` acts only on an embedding change. After a change of metric, fields, or vector field, call `Vectors.sync.reindex` and write the rows again. Filter indexes are not part of the fingerprint. Creating an index never overwrites an existing one.

## Check that vectors are available

Add to `DocumentChunk`:

```python
@GET
def status(self):
    vectors = self.capabilities.vectors
    return {"enabled": vectors.enabled, "backend": vectors.metadata["backend"]}
```

```text
{'enabled': True, 'backend': 'sqlite-vectors'}
```

Call `self.capabilities.vectors.require(...)` when an endpoint cannot run without vectors.

Backends: [LanceDB](../08-adapters/07-lancedb.md) and [SQLite vectors](../08-adapters/09-sqlite-vectors.md).

`self.vectors` is the same `Vectors` proxy. `DocumentChunk.get_vector_spec()` returns the resolved table name, roles, and `__vector__` settings.

Factories generate retrieval models with a nested `Artefact(VectorModel)`: see [Factories and Artefacts](../05-composition/05-factories.md).

## Write your own backend

Pass a `VectorBackendProvider` as `vectors=`. It has a `name` and these methods:



| Provider method | Returns |
| --- | --- |
| `build_vector_backend(files=...)` | A `VectorBackend`, or `VectorBackendBuildResult(backend, metadata)` |
| `vector_backend_config()` | Capability metadata |
| `check_vector_readiness(app)` (async) | `bool` or `(bool, reason)` |





| `VectorBackend` method (all async) | Job |
| --- | --- |
| `create_index`, `delete_index` | Index lifecycle |
| `list_indexes`, `get_index_info` | Return `IndexInfo(name, dimension, metric, vector_count, config)` |
| `ensure_fts_index`, `ensure_filter_indexes` | Create missing indexes. The filter call may do nothing |
| `optimize_index(index_name, cleanup_older_than=None)` | Compact |
| `upsert_vectors`, `delete_vectors` | Write. `delete_vectors` also takes equality `filters` |
| `scan_rows` | One page of a fixed snapshot |
| `query`, `query_many` | Run a `VectorQuery`, or a batch in order |



A backend does not embed: the application embeds queries and documents. `vector_schema_identity(model_cls, embedding, *, table_name=None)` returns the `VectorSchemaIdentity` that an index must match.

## Errors and limits

All errors below except `ValueError` and `VectorModelMetaError` are in `stackemic.vectors` and derive from `VectorError`. Outside `debug_errors`, a 500 answers with code `internal_error`.



| You see | Why | Do this |
| --- | --- | --- |
| `VectorIndexNotFoundError` 404 `vector_index_not_found` | No write created the index yet | Write a row, or call `ensure_schema` |
| `VectorDimensionMismatchError` 422 `vector_dimension_mismatch`, with `expected` and `got` | Wrong vector size | Use the size of `Vector[n]` |
| `VectorSearchModeError` 422 `vector_search_mode_unsupported` | Fuzzy search on `SQLiteVectors` | Use `.fts()` or LanceDB |
| `VectorSearchError` 500 `vector_search_error`, `has no full-text index on field 'text'` | `SQLiteVectors`, no `fts` declaration | Declare `__vector__["fts"]` |
| `VectorError` 500 `vector_error`, `has no field 'published'` | `SQLiteVectors`, filter on an undeclared field | Filter on declared fields |
| `VectorError`, `Invalid vector scan cursor` | Changed or foreign cursor | Start the scan again |
| `VectorError`, `Vector scan snapshot is unavailable` | Compaction removed the version | Scan again, keep versions longer |
| `VectorError`, `Tenant-scoped vector models require a trusted tenant context` | No tenant | Authenticate the caller |
| `VectorError`, `Client tenant override is forbidden` | Another tenant than the caller's | Use the caller's tenant |
| `VectorCompatibilityError` 409 `vector_compatibility_error`, `fingerprint mismatch` | Index and model differ | Rebuild after an embedding change. Else `Vectors.sync.reindex`, then write the rows |
| `VectorRebuildRequiredError` 409 `vector_rebuild_required` | Index built with another embedding | `Vectors.rebuild(Model)` |
| `VectorError`, `Cosine vectors must have non-zero norm` | All-zero vector with the cosine metric | Send a non-zero vector |
| `ValueError` from `search_many` or `scan` | Both or neither input, blank text, `page_size` not positive | Fix the arguments |
| `ValueError` 500, `Vector $contains filters need a field that holds lists` | `SQLiteVectors`, `__contains` on a string | Use `__prefix` or `.fts()` |
| `VectorModelMetaError` (a `TypeError`) at class definition | Invalid declaration | Fix the class |



Do not manage vector indexes with SQL migrations or SQL relationships.

## Next step

- [Add vector retrieval](../06-capabilities/04-vectors.md): the walkthrough
- [LanceDB](../08-adapters/07-lancedb.md): LanceDB setup and behavior
