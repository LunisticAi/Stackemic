"""Embedded columns: write SQL rows only, and Stackemic keeps their vectors in LanceDB.

``Embedded(...)`` marks the columns to index. No endpoint writes a vector: each commit that
changes a marked column queues a durable job, and the job embeds the row again. A search
therefore sees a change shortly after the commit, not in the same transaction.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from zlib import crc32

from stackemic import DELETE, GET, PATCH, BaseModel, Session, Stack, Stackemic, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import EmbedderSpec, EmbeddingBatch, EmbeddingIdentity, ThreadExecution
from stackemic.errors import NotFoundError
from stackemic.schema import Integer, Mapped, String, Text, mapped_column
from stackemic.vectors import Embedded, VectorIndexNotFoundError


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


class Document(Stack(BaseModel)):
    """Documents whose title and body are searchable by meaning."""

    __tablename__ = "documents"
    __embedded__ = {"semantic": {"text": lambda row: f"# {row.title}\n\n{row.body}"}}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(
        mapped_column(String(200), nullable=False, doc="Title of the document."), "semantic"
    )
    body: Mapped[str] = Embedded(
        mapped_column(Text, nullable=False, doc="Text of the document."), "semantic"
    )

    def post(self, title, body) -> Document:
        """Store a document."""
        row = Document(title=title, body=body)
        Session.add(row)
        Session.commit()
        return row

    @PATCH("{id}")
    def revise(self, id, body) -> Document:
        """Replace the text of a document."""
        row = Session.get(Document, id)
        if row is None:
            raise NotFoundError(f"document {id} does not exist")
        row.body = body
        Session.commit()
        return row

    @DELETE("{id}")
    def remove(self, id) -> dict[str, int]:
        """Remove a document."""
        row = Session.get(Document, id)
        if row is None:
            raise NotFoundError(f"document {id} does not exist")
        Session.delete(row)
        Session.commit()
        return {"id": id}

    @GET
    async def search(self, query: str, limit: int = 3) -> list[str]:
        """Return the titles of the documents that are closest to the query, best first.

        Args:
            query: Text to compare with the documents.
            limit: Largest number of documents to return.
        """
        try:
            matches = await Vectors.resource(Document).query(query=query).limit(limit).records()
        except VectorIndexNotFoundError:  # no job has written a vector yet
            return []
        return [match.record.title for match in matches]


def build_app(root: Path) -> Stackemic:
    return Stackemic(
        "embedded-columns-lancedb",
        stacks=[Document],
        # Jobs and requests share this file: with WAL, a read never waits for a writer.
        database=SQLite(str(root / "app.db"), journal_mode="wal", busy_timeout_seconds=5),
        project_root=root,
        jobs={},  # the durable jobs that write the vectors
        vectors=LanceDB(uri=str(root / "lancedb")),
        embeddings={"semantic": SharedWords()},
        prefix="/api",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


async def search_until(documents, query: str, expected: list[str]) -> list[str]:
    """Search again until the jobs of the last commit have updated the index."""
    async with asyncio.timeout(20):
        while (found := await documents.search(query=query)) != expected:
            await asyncio.sleep(0.05)
    return found


async def main() -> None:
    with TemporaryDirectory() as directory:
        api = build_app(Path(directory))
        async with api.app.router.lifespan_context(api.app):
            documents = api.astack(Document)
            bread = await documents.post(title="Bread", body="Knead the dough and bake it.")
            await documents.post(title="Soup", body="Simmer vegetables in stock.")
            query = "simmer vegetables"
            print("after two inserts:", await search_until(documents, query, ["Soup", "Bread"]))

            await documents.revise(id=bread.id, body="Simmer vegetables, simmer vegetables.")
            print("after an update:", await search_until(documents, query, ["Bread", "Soup"]))

            await documents.remove(id=bread.id)
            print("after a delete:", await search_until(documents, query, ["Soup"]))


if __name__ == "__main__":
    asyncio.run(main())
