# Stackemic SQLite Vectors Adapter

Exact vector search for Stackemic applications, in one SQLite file. It is configured
through `vectors=`, not as an HTTP or server adapter.

Install it with `python -m pip install stackemic-sqlite-vectors`. It needs only
`numpy` and the `sqlite3` module of Python, so it runs where LanceDB has no wheel,
such as a Mac with an Intel processor.

```python
from typing import Literal

from stackemic import GET, POST, Embeddings, Stack, Stackemic, Vectors
from stackemic.adapters.sqlite_vectors import SQLiteVectors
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
    vectors=SQLiteVectors(cache_bytes=512 * 1024 * 1024),
    embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

`DeterministicEmbedder` is for tests: it does not know the meaning of a text. Use a real
provider, such as `OpenAIEmbedder`, in an application.

The default file is `vectors.db` in the framework data folder. Give `path` to use another
file, never the application database: the backend refuses a file that holds other tables.

A search applies its filters in SQL and then compares every remaining vector, so it
returns the true nearest rows. Use it for up to about 300,000 vectors per search after
filters, and LanceDB above that. A search is fast when the vectors fit in `cache_bytes`
(rows x dimensions x 4 bytes). Above that limit, each search reads the rest from the file.

Full-text search uses FTS5 with BM25, and hybrid search uses reciprocal rank fusion. The
search modes are `semantic`, `fts` and `hybrid`. A fuzzy search raises
`VectorSearchModeError`.

Reads and writes of several processes can use the file at the same time. A scan reads one
snapshot; `snapshot_retention` sets how long a replaced row stays readable for it.

Project documentation: <https://github.com/LunisticAi/Stackemic/tree/main/docs>
