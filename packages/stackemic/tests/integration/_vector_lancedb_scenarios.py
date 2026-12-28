from __future__ import annotations

from pathlib import Path
from typing import Literal

from stackemic import DELETE, GET, POST, Stack, Stackemic, Vectors
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import Embed, Key, Tenant, Vector, VectorModel


class ChannelVector(VectorModel):
    __tablename__ = "channel_vectors"

    artifact_id: Key[str]
    kb_id: Tenant[str]
    vector_text: Embed[Literal["semantic"]]
    channel: str
    path: str
    kind: str
    vector: Vector[3] | None = None

    @POST("index")
    async def index(self, artifact_id, kb_id, vector_text, channel, path, kind):
        await Vectors.add(
            ChannelVector(
                artifact_id=artifact_id,
                kb_id=kb_id,
                vector_text=vector_text,
                channel=channel,
                path=path,
                kind=kind,
            )
        )
        return {"artifact_id": artifact_id, "indexed": True}

    @GET("search")
    async def search(
        self,
        kb_id: str,
        query: str,
        limit: int = 10,
        channel_filter: str | None = None,
        path_prefix: str | None = None,
        include_deleted: bool = False,
    ):
        resource = Vectors.resource(ChannelVector).tenant(kb_id).query(query=query).limit(limit)
        if channel_filter is not None:
            resource = resource.where(channel=channel_filter)
        if path_prefix is not None:
            resource = resource.where(path__prefix=path_prefix)
        if not include_deleted:
            resource = resource.where(kind__in=["note", "doc"])
        return await resource.rows()

    @DELETE("{artifact_id}")
    async def remove(self, artifact_id: str):
        deleted = await Vectors.delete(ChannelVector(artifact_id=artifact_id))
        return {"artifact_id": artifact_id, "deleted": deleted}

    @POST("remove_many")
    async def remove_many(self, artifact_ids: list[str]):
        deleted = await Vectors.delete(ChannelVector, ids=artifact_ids)
        return {"deleted": deleted}

    @POST("reindex")
    async def rebuild_index(self):
        await Vectors.sync.reindex(ChannelVector)
        return {"reindexed": True}


def build_channel_app(root: Path) -> Stackemic:
    app = Stackemic(
        "channel-vector-e2e",
        project_root=root,
        stacks=[Stack(ChannelVector)],
        database=SQLite(str(root / "app.db")),
        vectors=LanceDB(uri=str(root / "lancedb")),
        embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
        prefix="/api",
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    return app
