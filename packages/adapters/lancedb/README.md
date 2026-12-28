# Stackemic LanceDB Adapter

LanceDB-backed vector provider for Stackemic applications. It is configured
through `vectors=`, not as an HTTP or server adapter.

Install it with `python -m pip install stackemic-lancedb`.

```python
from typing import Literal

from stackemic import GET, POST, Embeddings, Stack, Stackemic, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import Embed, Key, Vector, VectorModel


class Page(VectorModel):
    __tablename__ = "pages"

    id: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[3]

    @POST
    async def add(self, id, text):
        await Vectors.add(Page(id=id, text=text))
        return {"id": id}

    @GET
    async def search(self, query: str):
        vector = await Embeddings("semantic").query(query)
        return await Vectors.query(Page).semantic(vector).limit(3).sources()


api = Stackemic(
    "docs",
    stacks=[Stack(Page)],
    database=SQLite("docs.db"),
    vectors=LanceDB(upsert_chunk_size=1_000, delete_chunk_size=10_000),
    embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

`DeterministicEmbedder` is for tests: it does not know the meaning of a text. Use a real
provider, such as `OpenAIEmbedder`, in an application.

`LanceDB` owns storage only. Text embedding belongs to `stackemic.embeddings`:
providers, devices, batching, caching, and process execution are documented on the
embeddings page of the Stackemic documentation. Vector models select a registered
embedding with `Embed[Literal["semantic"]]`. Declare FTS indexes through
`VectorModel.__vector__["fts"]`; Stackemic ensures them through the backend lifecycle.

Upserts accept iterators and use bounded Arrow batches inside one atomic LanceDB
`merge_insert`. The adapter never uses a delete-then-add fallback.

Reads (queries, scans, health, index info) take no lock and run at the same time.
Writes to one table run one at a time; writes to different tables run at the same
time. A query opens its table once and does not count rows. A delete runs one LanceDB
commit for each `delete_chunk_size` IDs, applies optional equality `filters` together
with the IDs, and returns the row count that LanceDB reports. Compact a table with
`optimize_index(name, cleanup_older_than=timedelta(...))`; the default keeps the
LanceDB retention of seven days, and a scan on a removed version fails with "Vector
scan snapshot is unavailable".

Cosine search applies LanceDB's cosine metric and maps `_distance` to exact
`score = 1 - _distance`. `score_kind="cosine_similarity"` distinguishes it
from bounded L2, dot, BM25, and RRF relevance. Raw provider values remain in
`raw_score`.

`query_many(...)` executes one correlated LanceDB multi-vector search.
Snapshot-bound scan cursors support typed `VectorResource.scan(...)`,
`iter_rows(...)`, and `export(...)`. Persisted metric, embedding fingerprint,
schema fingerprint, and actual Arrow field layout must match declarations. An index built
with another embedding identity refuses queries until `Vectors.rebuild(Model)` re-embeds it.

Project documentation: <https://github.com/LunisticAi/Stackemic/tree/main/docs>
