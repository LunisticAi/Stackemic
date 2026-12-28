"""An endpoint in a worker embeds with the models of the main process."""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
import textwrap
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.runtime.application_service.cli_workers import CliRequest, CliWorkerPool
from stackemic.runtime.workers.source import ApplicationSource, load_worker_pools

_APP = textwrap.dedent(
    """
    import os
    import time
    from pathlib import Path

    from stackemic import (
        GET,
        POST,
        BaseModel,
        Session,
        Stack,
        Stackemic,
    )
    from stackemic.adapters.cli import TyperAdapter
    from stackemic.adapters.lancedb import LanceDB
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.embeddings import DeterministicEmbedder, Embeddings
    from stackemic.schema import Integer, Mapped, Text, mapped_column
    from stackemic.vectors import Embedded, Vectors

    HERE = Path(__file__).parent


    class Recording(DeterministicEmbedder):
        def embed(self, texts):
            with (HERE / "pids").open("a") as log:
                log.write(f"{os.getpid()}\\n")
            if any("fail" in text for text in texts):
                raise RuntimeError("model failed")
            if any("block" in text for text in texts):
                while not (HERE / "release").exists():
                    time.sleep(0.02)
            return super().embed(texts)


    class Memo(Stack(BaseModel)):
        __tablename__ = "memos"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        body: Mapped[str] = Embedded(mapped_column(Text), "semantic")

        @POST("")
        def create(self, body: str) -> dict:
            Session.add(Memo(body=body))
            return {}

        @GET("search")
        async def search(self, q: str) -> dict:
            found = await Vectors.resource(Memo).query(query=q).limit(1).records()
            return {"found": [match.record.body for match in found], "me": os.getpid()}

        @POST("embed")
        async def embed(self, text: str) -> dict:
            client = Embeddings("semantic")
            return {
                "query": len(await client.query(text)),
                "documents": len(await client.documents([text, "more"])),
                "me": os.getpid(),
            }

        @POST("embed_sync")
        def embed_sync(self, text: str) -> dict:
            client = Embeddings("semantic").sync
            return {
                "query": len(client.query(text)),
                "documents": len(client.documents([text, "more"])),
            }

        @POST("warm")
        async def warm(self) -> dict:
            runtime = Embeddings.get()
            await runtime.warm("semantic")
            return {
                "ready": runtime.query_ready("semantic"),
                "embeddings": sorted(runtime.stats().by_embedding),
            }

        @POST("slow", resilience={"timeout_seconds": 0.5})
        async def slow(self) -> dict:
            await Embeddings("semantic").query("block")
            return {}


    class Page(Stack(BaseModel)):
        __tablename__ = "pages"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @POST("embed")
        async def embed(self, text: str) -> dict:
            return {"query": len(await Embeddings("semantic").query(text)), "me": os.getpid()}


    child = Stackemic(
        "child",
        stacks=[Page],
        database=SQLite(str(HERE / "child.db")),
        policy_defaults={"auth": {"enabled": False}},
        mode="dev",
        embeddings={"semantic": Recording(4)},
    )
    api = Stackemic(
        "embedding-probe",
        stacks=[Memo],
        apps=[child],
        apps_modes={"child": "merge"},
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(str(HERE / "app.db")),
        mode="dev",
        prefix="/api",
        project_root=HERE,
        policy_defaults={"auth": {"enabled": False}},
        schema_management={"mode": "bootstrap"},
        jobs={},
        vectors=LanceDB(uri=str(HERE / "lancedb")),
        embeddings={"semantic": Recording(3)},
    )
    api.typer.application("ops", endpoints="*")
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("all", endpoints=["*"], processes=1)
    """
)


@pytest.fixture
def directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    yield tmp_path
    (tmp_path / "release").touch()
    sys.modules.pop("app", None)


def _model_pids(directory: Path) -> set[int]:
    return {int(line) for line in (directory / "pids").read_text().split()}


@asynccontextmanager
async def _serve() -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    api = importlib.import_module("app").api
    async with application_lifespan_for(api).lifespan(api.app):
        load_worker_pools(api)
        await api.workers.start()
        try:
            transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://probe") as client:
                yield api, client
        finally:
            await api.workers.stop()


def _path(api: Any, owner: str, method: str) -> str:
    return next(
        route.path
        for route in api.config.iter_routes()
        if route.method_name == method and route.owner == owner
    )


async def test_every_form_embeds_in_the_main_process(directory: Path) -> None:
    async with _serve() as (api, client):
        embed = await client.post(_path(api, "Memo", "embed"), json={"text": "a"})
        sync = await client.post(_path(api, "Memo", "embed_sync"), json={"text": "b"})
        warm = await client.post(_path(api, "Memo", "warm"))
        page = await client.post(_path(api, "Page", "embed"), json={"text": "c"})

    assert embed.json() == {"query": 3, "documents": 2, "me": embed.json()["me"]}
    assert sync.json() == {"query": 3, "documents": 2}
    assert warm.json() == {"ready": True, "embeddings": ["semantic"]}
    assert page.json() == {"query": 4, "me": embed.json()["me"]}
    assert embed.json()["me"] != os.getpid()
    assert _model_pids(directory) == {os.getpid()}


async def test_a_vector_search_of_a_worker_embeds_in_the_main_process(directory: Path) -> None:
    async with _serve() as (api, client):
        await client.post(_path(api, "Memo", "create"), json={"body": "physics"})
        async with asyncio.timeout(20):
            while True:
                found = await client.get(_path(api, "Memo", "search"), params={"q": "physics"})
                if found.json().get("found"):
                    break
                await asyncio.sleep(0.05)

    assert found.json()["found"] == ["physics"]
    assert _model_pids(directory) == {os.getpid()}


async def test_an_embedding_error_keeps_its_code(directory: Path) -> None:
    async with _serve() as (api, client):
        failed = await client.post(_path(api, "Memo", "embed"), json={"text": "fail"})

    assert failed.json()["detail"]["code"] == "embedding_failed"


async def test_a_timeout_cancels_the_open_embedding(directory: Path) -> None:
    async with _serve() as (api, client):
        slow = await client.post(_path(api, "Memo", "slow"))
        async with asyncio.timeout(5):
            while api.embedding_runtime._inflight:
                await asyncio.sleep(0.02)
        (directory / "release").touch()

    assert slow.json()["detail"]["code"] == "request_timeout"


async def test_a_cli_command_embeds_in_the_main_process(directory: Path) -> None:
    api = importlib.import_module("app").api
    pool = CliWorkerPool(
        app_name="embedding-probe",
        loader=ApplicationSource(
            module_name="app", path=os.path.realpath(directory / "app.py")
        ).load,
        max_workers=1,
        application=api,
    )
    async with application_lifespan_for(api).lifespan(api.app):
        try:
            result = await pool.run(
                CliRequest(
                    argv=("memo", "embed", "--text", "cli"),
                    workspace=str(directory),
                    application_context={"headers": {}},
                    environment={},
                    application="ops",
                )
            )
        finally:
            await asyncio.to_thread(pool.shutdown)

    assert result["exit_code"] == 0, result
    assert _model_pids(directory) == {os.getpid()}
