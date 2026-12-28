"""One vector index that the main process and pool workers write and search together."""

from __future__ import annotations

import importlib
import os
import sys
import textwrap
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

_APP = textwrap.dedent(
    """
    import os
    from pathlib import Path
    from typing import Literal

    from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic, Vectors
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.embeddings import DeterministicEmbedder
    from stackemic.schema import Integer, Mapped, Text, mapped_column
    from stackemic.vectors import Embed, Embedded, Key, Vector, VectorModel

    BACKEND_IMPORT

    HERE = Path(__file__).parent


    class Chunk(VectorModel):
        __tablename__ = "chunks"
        __vector__ = {"metric": "cosine"}

        id: Key[str]
        text: Embed[Literal["semantic"]]
        vector: Vector[3]


    async def add(start: int, count: int) -> dict:
        await Vectors.add_all(
            [
                Chunk(id=f"c{number}", text=f"chunk {number}", vector=[1.0, 0.0, 0.0])
                for number in range(start, start + count)
            ]
        )
        return {"pid": os.getpid()}


    async def find() -> dict:
        found = await Vectors.query(Chunk).semantic([1.0, 0.0, 0.0]).limit(1000).rows()
        return {"pid": os.getpid(), "ids": sorted(row["id"] for row in found)}


    class Document(Stack(BaseModel, Chunk)):
        __tablename__ = "vector_probe_documents"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        body: Mapped[str] = Embedded(mapped_column(Text), "semantic")

        @POST("main/add", auth=False)
        async def main_add(self, start: int, count: int) -> dict:
            return await add(start, count)

        @POST("worker/add", auth=False)
        async def worker_add(self, start: int, count: int) -> dict:
            return await add(start, count)

        @GET("main/find", auth=False)
        async def main_find(self) -> dict:
            return await find()

        @GET("worker/find", auth=False)
        async def worker_find(self) -> dict:
            return await find()

        @POST("worker/write", auth=False)
        def worker_write(self, body: str) -> dict:
            document = Document(body=body)
            Session.add(document)
            Session.flush()
            return {"pid": os.getpid(), "id": document.id}

        @GET("worker/search", auth=False)
        async def worker_search(self, query: str) -> dict:
            matches = await Vectors.resource(Document).query(query=query).limit(5).records()
            return {"pid": os.getpid(), "bodies": [match.record.body for match in matches]}


    api = Stackemic(
        "vector-probe",
        stacks=[Document],
        adapters=[StarletteAdapter()],
        database=SQLite(str(HERE / "app.db")),
        jobs={},
        vectors=BACKEND,
        embeddings={"semantic": DeterministicEmbedder(dimensions=3)},
        mode="dev",
        prefix="/api",
        schema_management={"mode": "bootstrap"},
    )
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool(
        "vectors",
        endpoints=[
            "Document.worker_add",
            "Document.worker_find",
            "Document.worker_write",
            "Document.worker_search",
        ],
        processes=4,
    )
    """
)

_PATH = "/api/vector_probe_documents"


def _get(client: TestClient, path: str, **params: Any) -> Any:
    response = client.get(f"{_PATH}/{path}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _post(client: TestClient, path: str, **body: Any) -> Any:
    response = client.post(f"{_PATH}/{path}", json=body)
    assert response.status_code < 300, response.text
    return response.json()


def _a_worker_finds_what_the_main_process_wrote(client: TestClient) -> None:
    for number in range(3):
        assert _post(client, "main/add", start=number, count=1)["pid"] == os.getpid()
        found = _get(client, "worker/find")
        assert found["pid"] != os.getpid()
        assert found["ids"] == [f"c{item}" for item in range(number + 1)]


def _the_main_process_finds_what_a_worker_wrote(client: TestClient) -> None:
    for number in range(3):
        assert _post(client, "worker/add", start=number, count=1)["pid"] != os.getpid()
        found = _get(client, "main/find")
        assert found["pid"] == os.getpid()
        assert found["ids"] == [f"c{item}" for item in range(number + 1)]


def _workers_search_while_both_sides_write(client: TestClient) -> None:
    batches, size = 10, 5
    _post(client, "main/add", start=0, count=size)
    writers = {"main/add": range(1, batches), "worker/add": range(batches, 2 * batches)}
    pids: set[int] = set()

    def write(path: str, numbers: range) -> None:
        for number in numbers:
            _post(client, path, start=number * size, count=size)

    def search() -> None:
        seen: set[str] = set()
        while not all(writer.done() for writer in writing):
            answer = _get(client, "worker/find")
            found = set(answer["ids"])
            pids.add(answer["pid"])
            # A committed vector never disappears, also when another worker answers.
            assert seen <= found
            seen = found

    with ThreadPoolExecutor(6) as executor:
        writing = [executor.submit(write, path, numbers) for path, numbers in writers.items()]
        searching = [executor.submit(search) for _ in range(4)]
        for future in (*writing, *searching):
            future.result(120)

    assert len(pids) > 1
    assert len(_get(client, "worker/find")["ids"]) == 2 * batches * size


def _an_embedded_index_follows_a_write_in_a_worker(client: TestClient) -> None:
    assert _post(client, "worker/write", body="a red apple")["pid"] != os.getpid()
    deadline = time.monotonic() + 30
    while True:
        response = client.get(f"{_PATH}/worker/search", params={"query": "a red apple"})
        found = response.json()
        if found.get("bodies") == ["a red apple"]:
            break
        # The job of the first write creates the index.
        assert response.status_code == 200 or (
            found["detail"]["code"] == "vector_index_not_found"
        ), response.text
        assert time.monotonic() < deadline, found
        time.sleep(0.1)
    assert found["pid"] != os.getpid()


SCENARIOS: tuple[Callable[[TestClient], None], ...] = (
    _a_worker_finds_what_the_main_process_wrote,
    _the_main_process_finds_what_a_worker_wrote,
    _workers_search_while_both_sides_write,
    _an_embedded_index_follows_a_write_in_a_worker,
)


def run_scenario(
    scenario: Callable[[TestClient], None],
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    backend_import: str,
    backend: str,
) -> None:
    """Serve an application with this backend and four workers, and run one scenario."""

    source = _APP.replace("BACKEND_IMPORT", backend_import).replace("BACKEND", backend)
    (directory / "app.py").write_text(source, encoding="utf-8")
    (directory / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(directory))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    try:
        api = importlib.import_module("app").api
        with TestClient(api.app) as client:
            scenario(client)
    finally:
        sys.modules.pop("app", None)
