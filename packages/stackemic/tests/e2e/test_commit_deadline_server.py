"""A call that says "timed out" stored nothing, and a call that stored its data says so.

The tests run on a real server, with and without a worker pool, over HTTP and MCP. An event of
SQLAlchemy makes a commit slow, so the deadline of a call passes while its commit runs.
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from ._worker_server import WAIT_SECONDS, WorkerServer, served

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_DEADLINE = 0.5
_LOCK_WAIT = 5.0

_APP = f"""
import asyncio
import time
from pathlib import Path

from sqlalchemy import Engine, event
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.plugins.idempotency import Idempotency
from stackemic.schema import Integer, Mapped, String, mapped_column

HERE = Path(__file__).parent
LIMIT = {{"timeout_seconds": {_DEADLINE}}}


@event.listens_for(Engine, "before_cursor_execute")
def note_slow_row(connection, cursor, statement, parameters, context, executemany) -> None:
    if statement.startswith("INSERT INTO notes") and "slow commit" in str(parameters):
        connection.info["slow"] = True


@event.listens_for(Engine, "commit")
def commit_slowly(connection) -> None:
    if connection.info.pop("slow", False):
        with (HERE / "commits").open("a") as commits:
            commits.write("slow\\n")
        time.sleep({_DEADLINE * 2})


class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(String(100), nullable=False)

    @POST("add", resilience=LIMIT)
    def add(self, text: str, seconds: float = 0) -> dict:
        time.sleep(seconds)
        Session.add(Note(text=text))
        return {{"text": text}}

    @POST("aadd", resilience=LIMIT)
    async def aadd(self, text: str, seconds: float = 0) -> dict:
        await asyncio.sleep(seconds)
        Session.add(Note(text=text))
        return {{"text": text}}

    @POST("once", resilience=LIMIT, idempotency={{"scope": "application"}})
    def once(self, text: str) -> dict:
        Session.add(Note(text=text))
        return {{"text": text}}

    @GET("ready")
    def ready(self) -> dict:
        return {{}}


api = Stackemic(
    "commit-deadline-e2e",
    stacks=[Note],
    prefix="/api",
    mode="dev",
    project_root=HERE,
    database=SQLite(
        str(HERE / "app.db"), journal_mode="wal", busy_timeout_seconds={_LOCK_WAIT}
    ),
    schema_management={{"mode": "bootstrap"}},
    adapters=[StarletteAdapter(), FastMCPAdapter()],
    plugins=[Idempotency()],
    policy_defaults={{"auth": {{"enabled": False, "required": False}}}},
    shutdown_timeout_seconds=1.0,
)
api.fastmcp.server(
    "default", endpoints=["Note.add"], access="public", transports=("streamable-http",)
)
app = api.app
"""

_WORKERS = """
from app import api

api.workers.pool("notes", endpoints=["Note.add", "Note.aadd", "Note.once"], processes=2)
"""


class _Server(WorkerServer):
    ready_path = "/api/notes/ready"

    def notes(self) -> list[str]:
        return self.rows("SELECT text FROM notes ORDER BY id")


@pytest.fixture(params=[None, _WORKERS], ids=["main", "pool"])
def server(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[_Server]:
    yield from served(_Server(tmp_path, _APP, request.param))


def _is_timeout(response: httpx.Response) -> bool:
    return response.status_code == 503 and response.json()["detail"]["code"] == "request_timeout"


@pytest.mark.parametrize("path", ["add", "aadd"])
async def test_a_commit_that_passes_the_deadline_answers_with_the_result(
    server: _Server, path: str
) -> None:
    async with server.client() as client:
        saved = await client.post(f"/notes/{path}", json={"text": "slow commit"})
        after = await client.post(f"/notes/{path}", json={"text": "after"})

    assert server.lines("commits") == ["slow"]
    assert (saved.status_code, saved.json()) == (201, {"text": "slow commit"}), saved.text
    assert after.status_code == 201, after.text
    assert server.notes() == ["slow commit", "after"]


async def test_a_retry_after_a_slow_commit_writes_one_row(server: _Server) -> None:
    async with server.client(**{"idempotency-key": "slow"}) as client:
        first = await client.post("/notes/once", json={"text": "slow commit"})
        again = await client.post("/notes/once", json={"text": "slow commit"})

    assert (first.status_code, first.json()) == (201, {"text": "slow commit"}), first.text
    assert (again.status_code, again.json()) == (201, {"text": "slow commit"}), again.text
    assert again.headers["idempotency-replayed"] == "true"
    assert server.notes() == ["slow commit"]


async def test_an_mcp_call_with_a_slow_commit_returns_its_result(server: _Server) -> None:
    async with Client(
        StreamableHttpTransport(f"http://127.0.0.1:{server.port}/mcp/default")
    ) as client:
        (tool,) = await client.list_tools()
        result = await client.call_tool(tool.name, {"text": "slow commit"}, raise_on_error=False)

    assert not result.is_error, result.content
    assert "slow commit" in str(result.content)
    assert server.notes() == ["slow commit"]


async def test_a_call_that_waits_for_the_write_lock_ends_at_its_deadline(server: _Server) -> None:
    async with server.client() as client:
        with closing(sqlite3.connect(server.directory / "app.db")) as other:
            other.execute("BEGIN IMMEDIATE")
            started = time.monotonic()
            late = await client.post("/notes/add", json={"text": "late"})
            seconds = time.monotonic() - started
            other.rollback()
        # The late write gets the lock now, and must not keep its row.
        async with asyncio.timeout(WAIT_SECONDS):
            after = await client.post("/notes/add", json={"text": "after"})
            while _is_timeout(after):
                after = await client.post("/notes/add", json={"text": "after"})

    assert _is_timeout(late), late.text
    if not server.pooled:
        # A worker takes the lock in its commit step, which ends before the pool answers.
        assert seconds < _LOCK_WAIT
    assert after.status_code == 201, after.text
    assert server.notes() == ["after"]


async def test_the_answer_near_the_deadline_always_says_what_is_stored(server: _Server) -> None:
    chance = random.Random(20261225)
    calls = [
        (f"{path} {number}", path, _DEADLINE + chance.uniform(-0.03, 0.01))
        for path in ("add", "aadd")
        for number in range(150)
    ]
    waiting = iter(calls)
    stored: set[str] = set()
    outcomes: Counter[tuple[str, int]] = Counter()

    async def caller(client: httpx.AsyncClient) -> None:
        for text, path, seconds in waiting:
            response = await client.post(f"/notes/{path}", json={"text": text, "seconds": seconds})
            outcomes[path, response.status_code] += 1
            if response.is_success:
                stored.add(text)
            else:
                detail = response.json()["detail"]
                assert detail["code"] in {"request_timeout", "worker_pool_busy"}, response.text

    async with asyncio.timeout(WAIT_SECONDS * 3), server.client() as client:
        async with asyncio.TaskGroup() as callers:
            for _ in range(2 if server.pooled else 12):
                callers.create_task(caller(client))

    for path in ("add", "aadd"):
        assert outcomes[path, 201] and outcomes[path, 503], outcomes
    assert sorted(server.notes()) == sorted(stored), (outcomes, set(server.notes()) ^ stored)
