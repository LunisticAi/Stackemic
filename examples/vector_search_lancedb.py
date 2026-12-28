"""Search SQL documents by meaning, by several texts at once, and by approximate spelling.

``Document`` rows are the source of truth in SQL. ``DocumentChunk`` keeps the searchable text of
each document in LanceDB. Both have a tenant key, so one workspace never reads the rows of
another one: ``tenant_scope("<workspace>")`` selects the workspace, and no query names it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from zlib import crc32

from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic, Vectors, tenant_scope
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import EmbedderSpec, EmbeddingBatch, EmbeddingIdentity, ThreadExecution
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.vectors import Embed, Key, Tenant, Vector, VectorModel


class SharedWords:
    """Embedder that compares texts by the words they share. It needs no model and no network.

    An application uses ``OpenAIEmbedder`` or ``SentenceTransformersEmbedder`` in its place.
    """

    identity = EmbeddingIdentity("example", "shared-words", revision="1", dimensions=256)
    batch_size = 64
    execution = ThreadExecution()

    def spec(self) -> EmbedderSpec:
        return EmbedderSpec(f"{__name__}:SharedWords", {})

    def load(self) -> None:
        """Nothing to load."""

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        vectors = [[0.0] * self.identity.dimensions for _ in texts]
        for vector, text in zip(vectors, texts):
            for word in re.findall(r"\w+", text.lower()):
                vector[crc32(word.encode()) % len(vector)] += 1.0
        return EmbeddingBatch(vectors)


class DocumentChunk(VectorModel):
    """The searchable text of one document."""

    __tablename__ = "document_chunks"
    __source__ = "Document"
    __source_ids__ = ["document_id"]
    __vector__ = {"fts": {"field": "text", "fuzziness": 1, "index": {"stem": False}}}

    id: Key[str]
    document_id: int
    workspace_id: Tenant[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[256]


class Document(Stack(BaseModel, DocumentChunk)):
    """Store documents in SQL and find them through their vector rows."""

    __tablename__ = "documents"
    __tenant_key__ = "workspace_id"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, doc="Title of the document.")
    body: Mapped[str] = mapped_column(String(1000), nullable=False, doc="Text of the document.")

    @POST
    async def add(self, title, body) -> dict[str, object]:
        """Store a document in SQL, then index its text."""
        row = Document(title=title, body=body)
        Session.add(row)
        await Session.acommit()
        await Vectors.add(
            DocumentChunk(
                id=str(row.id),
                document_id=row.id,
                workspace_id=row.workspace_id,
                text=f"{title}. {body}",
            )
        )
        return {"id": row.id, "title": row.title}

    @GET
    async def search(self, query: str, limit: int = 3) -> list[dict[str, object]]:
        """Return the documents that are closest to the query, best first.

        Args:
            query: Text to compare with the documents.
            limit: Largest number of documents to return.
        """
        found = await Vectors.resource(DocumentChunk).query(query=query).limit(limit).search()
        return [_match(result) for result in found.results]

    @GET
    async def search_many(
        self, queries: list[str], limit: int = 1
    ) -> list[list[dict[str, object]]]:
        """Search several texts with one embedding call. Group n answers query n.

        Args:
            queries: Texts to compare with the documents.
            limit: Largest number of documents in each group.
        """
        groups = await Vectors.resource(DocumentChunk).limit(limit).search_many(texts=queries)
        return [[_match(result) for result in group.results] for group in groups]

    @GET
    async def fuzzy(self, query: str, limit: int = 3) -> list[dict[str, object]]:
        """Find documents by a word with small spelling differences.

        Args:
            query: Word to look for.
            limit: Largest number of documents to return.
        """
        rows = await Vectors.query(DocumentChunk).fuzzy(query).limit(limit).rows()
        return [{"id": row["document_id"], "text": row["text"]} for row in rows]


def _match(result) -> dict[str, object]:
    """Join one vector result to its SQL document. Compare scores of one ``score_kind`` only."""
    document = Session.get(Document, int(result.id))
    return {
        "id": document.id,
        "title": document.title,
        "score": result.score,
        "score_kind": result.score_kind,
    }


def build_app(root: Path) -> Stackemic:
    return Stackemic(
        "vector-search-lancedb",
        stacks=[Document],
        database=SQLite(str(root / "app.db")),
        project_root=root,
        vectors=LanceDB(uri=str(root / "lancedb")),
        embeddings={"semantic": SharedWords()},
        prefix="/api",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


async def main() -> None:
    with TemporaryDirectory() as directory:
        api = build_app(Path(directory))
        async with api.app.router.lifespan_context(api.app):
            documents = api.astack(Document)

            with tenant_scope("kitchen"):
                await documents.add(title="Bread", body="Knead the dough, then bake it.")
                await documents.add(title="Soup", body="Simmer the vegetables in stock.")
                await documents.add(title="Salad", body="Slice the cucumber and add oil.")
            with tenant_scope("garage"):
                await documents.add(title="Brakes", body="Bake no brake pads: replace them.")

            with tenant_scope("kitchen"):
                found = await documents.search(query="how to bake the dough")
                print("closest in kitchen:", found[0]["title"])
                groups = await documents.search_many(
                    queries=["simmer vegetables", "slice a cucumber"]
                )
                print("one group per query:", [group[0]["title"] for group in groups])
                fuzzy = await documents.fuzzy(query="cucumbr")
                print("fuzzy 'cucumbr':", [row["text"] for row in fuzzy])

            with tenant_scope("garage"):
                found = await documents.search(query="how to bake the dough")
                print("everything in garage:", [match["title"] for match in found])


if __name__ == "__main__":
    asyncio.run(main())
