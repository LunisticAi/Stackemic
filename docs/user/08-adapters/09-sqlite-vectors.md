# SQLite vectors

## Purpose and ownership

`SQLiteVectors` searches vectors by meaning, by word, or by both, and keeps them in one SQLite file.
The nearest-neighbor search is exact. Use it for a small or medium index, or where LanceDB has no wheel,
such as a Mac with an Intel processor.

## Install

```bash
uv add stackemic-sqlite-vectors
```

## Configure

`Note` declares its fields and its endpoints. `stacks=` accepts Stack classes, so register it as `Stack(Note)`.

```python title="app.py"
from typing import Literal

from stackemic import GET, POST, Stack, Stackemic, Vectors
from stackemic.adapters.sqlite_vectors import SQLiteVectors
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import Embed, Key, Vector, VectorModel

class Note(VectorModel):
    __tablename__ = "notes"
    __vector__ = {"metric": "cosine", "fts": {"field": "text"}}

    id: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3] | None = None

    @POST("index")
    async def index(self, id, text):
        await Vectors.add(Note(id=id, text=text))
        return {"id": id}

    @GET("similar")
    async def similar(self, query_vector: list[float]):
        query = Vectors.resource(Note).query(query_vector=query_vector)
        return (await query.limit(1).search()).results

    @GET("words")
    async def words(self, q: str):
        return await Vectors.query(Note).fts(q, field="text").rows()

    @GET("both")
    async def both(self, q: str):
        return await Vectors.resource(Note).query(query=q).limit(2).rows()

embedder = DeterministicEmbedder(dimensions=3)
api = Stackemic(
    "sqlite-vectors-demo",
    stacks=[Stack(Note)],
    database=SQLite(":memory:"),
    vectors=SQLiteVectors(path="vectors.db"),
    embeddings={"semantic": embedder},
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

## Verify

Save this file next to `app.py`. It indexes three notes, then reads them by meaning, by word, and by both.

```python title="verify.py"
from app import api, embedder
from stackemic.tooling.testing.helpers import LifespanTestClient

notes = {
    "alpha": "One SQLite file holds the vectors.",
    "beta": "Stackemic routes share one endpoint graph.",
    "gamma": "Deterministic embeddings need no network.",
}

with LifespanTestClient(api.app) as client:
    for note_id, text in notes.items():  # index
        client.post("/api/notes/index", json={"id": note_id, "text": text})

    vector = list(embedder.embed([notes["beta"]]).vectors[0])
    meaning = client.get("/api/notes/similar", params={"query_vector": vector}).json()
    words = client.get("/api/notes/words", params={"q": "network"}).json()  # by word
    both = client.get("/api/notes/both", params={"q": "network"}).json()  # hybrid
    print(meaning[0]["id"], meaning[0]["score_kind"], round(meaning[0]["score"], 3))
    print([(row["id"], round(row["score"], 3)) for row in words])
    print([(row["id"], round(row["score"], 4)) for row in both])

    assert meaning[0]["id"] == "beta", meaning
    assert [row["id"] for row in words] == ["gamma"], words
    assert "gamma" in [row["id"] for row in both], both
print("sqlite vector search verified")
```

```bash
uv run python verify.py
```

After the startup log, it prints:

```text
beta cosine_similarity 1.0
[('gamma', 0.349)]
[('beta', 0.0161), ('gamma', 0.0161)]
sqlite vector search verified
```

The example embedder hashes text, so only identical text is near by meaning.

## Set the backend options

In `app.py`, pass the options and add an endpoint to `Note` that reports them:

```python
from datetime import timedelta

# in class Note
@GET("settings")
def settings(self):
    return self.capabilities.vectors.metadata

# pass it as Stackemic(..., vectors=backend)
backend = SQLiteVectors(
    path="vectors.db",
    cache_bytes=64 * 1024 * 1024,
    snapshot_retention=timedelta(hours=2),
)
```

In the `with` block of `verify.py`, `print(client.get("/api/notes/settings").json())` prints:

```text
{'backend': 'sqlite-vectors', 'search_modes': ['semantic', 'fts', 'hybrid']}
```



| Option | Values | Default | Effect |
| --- | --- | --- | --- |
| `path` | `str` or `Path` | `<data>/_stackemic/sqlite-vectors/vectors.db` | The vector file. `<data>` is the `data` location of the application ([Files](../06-capabilities/16-files.md)). |
| `cache_bytes` | `int`, 0 or more | 256 MiB | The most memory that searches keep between calls. `0` keeps nothing. |
| `snapshot_retention` | `timedelta`, 0 or more | One hour | How long a replaced or deleted row stays readable for a scan that started before the change. |
| `required` | `bool` | `False` | `True`: `/_stackemic/ready` answers 503 `sqlite_vectors_unavailable` when the file does not open. |
| `enabled` | `bool` | `True` | `False` starts the application without vectors. A vector call then raises `RuntimeError`. |



Give the provider a file of its own, never the application database. A wrong type of `cache_bytes` or
`snapshot_retention` raises `TypeError`. A negative value, or a `path` that is empty, `:memory:`, or a
`file:` address, raises `ValueError`.

### Choose the backend for each platform

A model does not name a backend, so the application can choose one when it starts. In `app.py`:

```python
import platform
import sys

def vector_backend():
    if sys.platform == "darwin" and platform.machine() == "x86_64":
        from stackemic.adapters.sqlite_vectors import SQLiteVectors

        return SQLiteVectors()
    from stackemic.adapters.lancedb import LanceDB

    return LanceDB()

# in Stackemic(...)
    vectors=vector_backend(),
```

On Linux, `client.get("/api/notes/settings").json()["backend"]` is then `lancedb`. A change of backend does not move the rows: index them again from their source.

## Choose SQLiteVectors or LanceDB



| | `SQLiteVectors` | `LanceDB` |
| --- | --- | --- |
| Choose it for | Up to about 300,000 vectors per search after filters; no LanceDB wheel | Larger indexes, fuzzy search |
| Dependencies | `numpy` | `lancedb`, `pyarrow` |
| Storage | One SQLite file | A folder of tables |
| Semantic search | Exact | LanceDB vector search |
| Full text, hybrid | FTS5 BM25, reciprocal rank fusion | BM25, reciprocal rank fusion |
| Fuzzy search | `VectorSearchModeError` | Yes |
| Snapshot of a scan stays readable | One hour | Seven days |



## Search and rank

The model declares the metric and the text field in `__vector__`.
A search returns 10 results unless `.limit(n)` says otherwise. The FTS5 index changes in the same
transaction as the rows, so a write is searchable when it returns.



| Search | `score_kind` | `score` | `raw_score` |
| --- | --- | --- | --- |
| Semantic, `cosine` | `cosine_similarity` | `-1` to `1` | Distance |
| Semantic, `l2` | `l2_relevance` | `-1` to `1` | Squared distance |
| Semantic, `dot` | `dot_relevance` | `-1` to `1` | `1` minus the dot product |
| Full text | `fts_relevance` | `0` to `1` | BM25 relevance |
| Hybrid | `hybrid_relevance` | `0` to `1` | Sum of reciprocal ranks |



Higher `score` is better. A full-text search matches any word of the query. Text and hybrid ranks can
differ from LanceDB, which splits words differently.

### Full-text index options

Set them in `__vector__["fts"]["index"]`, for example `{"stem": True}`:



| Key | Allowed values | Default |
| --- | --- | --- |
| `stem` | `True`, `False` (English Porter stemmer) | `False` |
| `ascii_folding` | `True`, `False` (ignore accents) | `True` |
| `with_position` | `True`, `False` (no effect) | |



`base_tokenizer="simple"`, `language="English"`, `lower_case=True`, and `remove_stop_words=False` or
`None` are also accepted. Another key or value raises `VectorError`.

## Size the cache

A search applies its filters in SQL, then compares every remaining vector with the query.

```text
query ──▶ SQL filters ──▶ vectors in cache? ── yes ──▶ compare ──▶ nearest
                                  │                       ▲
                                  no ──▶ read the file ───┘
```

An index needs `rows x dimensions x 4` bytes: 100,000 vectors of
384 dimensions need 147 MiB, and 300,000 need 440 MiB. The part that does not fit is read again for each
search.

Times on one busy Linux machine (384 dimensions, two `numpy` threads):



| Vectors | `cache_bytes` | First search | Next searches |
| --- | --- | --- | --- |
| 20,000 | 256 MiB, all fit | 61 ms | 2.7 ms |
| 100,000 | 256 MiB, all fit | 828 ms | 12 ms |
| 300,000 | 1 GiB, all fit | 1.5 s | 31 ms |
| 300,000 | 256 MiB, part fits | 1.3 s | 370 ms |
| 300,000 | 0 | 0.8 s | 757 ms |



Declare `__vector__["filter_indexes"]` for the fields that searches filter on. On the same 300,000
vectors, a filter that selects one row in a hundred gave a search of 19 ms.

## Share the file and free space

Several processes can search while one writes. Writers take turns and wait up to 30 seconds. Keep the file on a local disk: the write-ahead log of
SQLite does not work on a network file system. Blocking calls run in worker threads.

A scan reads all its pages from the version of its first page. Writes remove versions older than
`snapshot_retention`. To free disk space, pass an age to `optimize`:

Add to `Note` (with `from datetime import timedelta`):

```python
    @POST("compact")
    async def compact(self):
        await Vectors.optimize(Note, cleanup_older_than=timedelta(hours=1))
        return {"compacted": True}
```

`client.post("/api/notes/compact").json()` in `verify.py` returns:

```text
{'compacted': True}
```



| Call | Removes old row versions | Compacts full text and frees disk space |
| --- | --- | --- |
| `Vectors.optimize(Note)` | Older than `snapshot_retention` | No |
| `Vectors.optimize(Note, cleanup_older_than=age)` | Older than `age` | Yes |



## Limits and failure behavior

For larger indexes, use [LanceDB](07-lancedb.md). The errors of every backend are in [Vector Search](../10-reference/15-vector-search.md).



| You see | Why | Do this |
| --- | --- | --- |
| `VectorSearchModeError` (422): "SQLite vectors do not support fuzzy search" | `.fuzzy(...)` | Use `.fts()`, or LanceDB |
| `VectorSearchError`: "has no full-text index" | A text search without `fts` on the field | Declare `__vector__['fts']` |
| `VectorSearchError`: "has several full-text fields" | A direct backend query names no field | Name the field |
| `VectorError`: "full-text indexes do not support" | An `fts.index` option that FTS5 cannot apply | Use the values above |
| `VectorError`: "Vector scan snapshot is unavailable" | The version of the scan is gone | Start the scan again, or raise `snapshot_retention` |
| `VectorError`: "is not a SQLite vector store" | `path` holds other tables, or is not SQLite | Give the provider its own file |
| `VectorError`: "has layout N; this version ... reads layout 1" | Another layout version wrote the file | Install the matching version, or use a new file |



With `required=False`, a file that does not open does not stop the start: vector requests answer 500.

## Related guides

- [Add vector retrieval](../06-capabilities/04-vectors.md): models, queries, and reconciliation
- [Vector Search](../10-reference/15-vector-search.md): the provider-neutral contract
