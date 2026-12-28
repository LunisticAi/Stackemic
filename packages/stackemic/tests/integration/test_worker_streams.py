"""A stream endpoint sends the same items, errors and end from a pool worker."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
import sys
import textwrap
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.core.execution.contracts import (
    ExecutionRequest,
    ExecutionStream,
    ExecutionStreamError,
)
from stackemic.runtime.workers.source import load_worker_pools

_APP = textwrap.dedent(
    """
    import asyncio
    import os
    import time
    from collections.abc import Iterator
    from pathlib import Path

    from stackemic import GET, POST, STREAM, BaseModel, Session, Stack, Stackemic
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.core.errors import NotFoundError, PermissionDeniedError
    from stackemic.core.execution.policies import PolicyPlugin
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, String, mapped_column
    from stackemic.stream import Stream
    from stackemic.workers import current_worker

    HERE = Path(__file__).parent


    def _worker() -> bool:
        return current_worker() is not None


    def _log(text: str) -> None:
        with (HERE / "log").open("a") as log:
            log.write(text + "\\n")


    class Tick(Stack(BaseModel)):
        __tablename__ = "ticks"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        text: Mapped[str] = mapped_column(String)

        @STREAM
        @GET("sync/{count}")
        def in_thread(self, count: int):
            Stream["seen"] = 0
            try:
                for number in range(count):
                    _log(f"made {number}")
                    Stream["seen"] += 1
                    yield {"n": Stream["seen"], "worker": _worker()}
            finally:
                _log("closed")

        @STREAM
        @GET("async/{count}")
        async def on_loop(self, count: int):
            Stream["seen"] = 0
            try:
                for number in range(count):
                    _log(f"made {number}")
                    Stream["seen"] += 1
                    yield {"n": Stream["seen"], "worker": _worker()}
            finally:
                _log("closed")

        @STREAM
        @GET("iterator")
        async def iterator(self) -> Iterator[dict]:
            return iter([{"n": 1, "worker": _worker()}])

        @STREAM
        @GET("early")
        def early(self):
            raise NotFoundError("No such stream.")

        @STREAM
        @GET("late")
        async def late(self):
            yield {"n": 1}
            raise NotFoundError("The stream broke.")

        @STREAM
        @GET("hidden")
        def hidden(self):
            yield {"n": 1}
            raise RuntimeError("secret detail")

        @STREAM
        @GET("refused")
        async def refused(self):
            _log("ran")
            yield {}

        @STREAM
        @GET("policy")
        async def policy(self):
            _log("ran")
            yield {}

        @STREAM
        @POST("kept")
        def kept(self, commit: bool):
            Session.get().add(Tick(text="kept"))
            Session.get().flush()
            yield {"stored": 1}
            if commit:
                Session.commit()
            yield {"stored": 2}

        @STREAM
        @GET("crash")
        def crash(self):
            yield {"n": 1}
            os._exit(3)

        @STREAM
        @GET("idle", resilience={"timeout_seconds": 0.5})
        def idle(self):
            yield {"n": 1}
            time.sleep(1.0)
            yield {"n": 2}

        @STREAM
        @GET("stuck", resilience={"timeout_seconds": 0.5})
        async def stuck(self) -> Iterator[dict]:
            await asyncio.sleep(30)
            return iter([])

        @GET("where")
        def where(self) -> dict:
            return {"pid": os.getpid(), "worker": _worker()}


    class Explode(PolicyPlugin):
        name = "explode"

        def after(self, context, config):
            if context.route_spec.method_name == "policy":
                raise NotFoundError("Post policy refused.")

        def finalize(self, context, config):
            if context.route_spec.method_name == "policy":
                _log("finalized")


    def authorize(route_spec, request, config) -> None:
        if getattr(request, "headers", {}).get("x-refused"):
            raise PermissionDeniedError("denied")


    api = Stackemic(
        "stream-probe",
        stacks=[Tick],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        database=SQLite(str(HERE / "app.db")),
        mode="dev",
        debug_errors=False,
        prefix="/api",
        schema_management={"mode": "bootstrap"},
        auth_policy=authorize,
        policy_plugins=[Explode()],
        policy_defaults={"auth": {"enabled": True}, "explode": {"enabled": True}},
    )
    api.fastmcp.server("default", endpoints=["Tick.on_loop", "Tick.late"], access="public")
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("ticks", endpoints=["Tick.*"], processes=1)
    """
)


class Probe:
    def __init__(self, directory: Path, pooled: bool) -> None:
        self.directory = directory
        self.pooled = pooled
        self.api: Any = None

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[httpx.AsyncClient]:
        api = self.api = importlib.import_module("app").api
        async with application_lifespan_for(api).lifespan(api.app):
            if self.pooled:
                load_worker_pools(api)
                await api.workers.start()
            try:
                transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://probe/api/ticks/"
                ) as client:
                    yield client
            finally:
                await api.workers.stop()

    async def stream(self, name: str, **values: Any) -> Any:
        """Open a stream below the adapters, where the test controls each item."""

        executor = self.api._executor
        route = next(r for r in executor.config.iter_routes() if r.method_name == name)
        result = await executor.execute(ExecutionRequest(route_spec=route, payload=values))
        assert isinstance(result, ExecutionStream)
        return result.chunks

    def log(self) -> list[str]:
        path = self.directory / "log"
        return path.read_text().splitlines() if path.exists() else []

    async def until_logged(self, line: str) -> None:
        deadline = time.monotonic() + 20
        while line not in self.log():
            assert time.monotonic() < deadline, f"{line!r} was never logged"
            await asyncio.sleep(0.02)

    def stored(self) -> int:
        with closing(sqlite3.connect(self.directory / "app.db")) as database:
            return database.execute("SELECT count(*) FROM ticks").fetchone()[0]


def _probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pooled: bool) -> Iterator[Probe]:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    yield Probe(tmp_path, pooled)
    sys.modules.pop("app", None)


@pytest.fixture(params=[False, True], ids=["main", "pool"])
def probe(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Probe]:
    yield from _probe(tmp_path, monkeypatch, request.param)


@pytest.fixture
def pooled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Probe]:
    yield from _probe(tmp_path, monkeypatch, True)


async def test_every_kind_of_stream_sends_the_same_events(probe: Probe) -> None:
    worker = str(probe.pooled).lower()
    async with probe.serve() as client:
        answers = [await client.get(path) for path in ("sync/2", "async/2", "iterator")]

    for answer, count in zip(answers, (2, 2, 1), strict=True):
        assert answer.status_code == 200
        assert answer.headers["content-type"].startswith("text/event-stream")
        body = answer.text.replace(" ", "")
        for number in range(1, count + 1):
            assert f'{{"n":{number},"worker":{worker}}}' in body
        assert body.count('"n":') == count


async def test_errors_before_and_after_the_first_item(probe: Probe) -> None:
    async with probe.serve() as client:
        early = await client.get("early")
        late = await client.get("late")
        hidden = await client.get("hidden")

    assert (early.status_code, early.json()["detail"]["message"]) == (404, "No such stream.")
    assert late.status_code == hidden.status_code == 200
    assert "The stream broke." in late.text
    assert '"status": 404' in late.text or '"status":404' in late.text
    assert "secret detail" not in hidden.text
    assert "Internal server error" in hidden.text


async def test_admission_and_post_policies_run_before_the_stream(probe: Probe) -> None:
    async with probe.serve() as client:
        refused = await client.get("refused", headers={"x-refused": "1"})
        policy = await client.get("policy")
        after = await client.get("where")

    assert refused.status_code == 403
    assert (policy.status_code, policy.json()["detail"]["message"]) == (
        404,
        "Post policy refused.",
    )
    assert probe.log() == ["finalized"]
    assert after.json()["worker"] is probe.pooled


@pytest.mark.parametrize("name", ["in_thread", "on_loop"])
async def test_the_generator_waits_for_a_slow_reader(probe: Probe, name: str) -> None:
    async with probe.serve():
        stream = await probe.stream(name, count=3)
        assert (await anext(stream))["n"] == 1
        await asyncio.sleep(0.3)
        assert probe.log() == ["made 0"]
        assert (await anext(stream))["n"] == 2
        await asyncio.sleep(0.3)
        assert probe.log() == ["made 0", "made 1"]
        assert [item["n"] async for item in stream] == [3]

    assert probe.log() == ["made 0", "made 1", "made 2", "closed"]


@pytest.mark.parametrize("name", ["in_thread", "on_loop"])
@pytest.mark.parametrize("items", [0, 1])
async def test_a_reader_that_leaves_closes_the_generator_and_keeps_the_worker(
    pooled: Probe, name: str, items: int
) -> None:
    async with pooled.serve() as client:
        before = (await client.get("where")).json()["pid"]
        stream = await pooled.stream(name, count=3)
        for _ in range(items):
            await anext(stream)
        await stream.aclose()
        if items:
            await pooled.until_logged("closed")
        after = (await client.get("where")).json()["pid"]
        restarted = pooled.api.workers.snapshot()["ticks"]["restarted_total"]

    assert (after, restarted) == (before, 0)
    assert pooled.log() == (["made 0", "closed"] if items else [])


@pytest.mark.parametrize("items", [0, 1, 2])
async def test_a_python_caller_that_leaves_frees_the_worker(pooled: Probe, items: int) -> None:
    async with pooled.serve() as client:
        stack = pooled.api.astack(importlib.import_module("app").Tick)
        stream = await stack.on_loop(count=2)
        for number in range(items):
            assert (await anext(stream))["n"] == number + 1
        await stream.aclose()
        after = await client.get("where")

    assert after.json()["worker"] is True


@pytest.mark.parametrize(("commit", "stored"), [(False, 0), (True, 1)])
async def test_a_stream_stores_only_what_it_commits(
    probe: Probe, commit: bool, stored: int
) -> None:
    async with probe.serve() as client:
        answer = await client.post("kept", json={"commit": commit})

    assert answer.status_code == 201 or answer.status_code == 200
    assert answer.text.count("stored") == 2
    assert probe.stored() == stored


async def test_a_crash_ends_the_stream_with_an_error(pooled: Probe) -> None:
    async with pooled.serve() as client:
        stream = await pooled.stream("crash")
        assert await anext(stream) == {"n": 1}
        with pytest.raises(ExecutionStreamError) as lost:
            await anext(stream)
        after = await client.get("where")

    assert (lost.value.status, lost.value.code) == (503, "worker_crashed")
    assert after.status_code == 200


async def test_the_request_timeout_ends_with_the_first_answer(probe: Probe) -> None:
    async with probe.serve() as client:
        idle = await client.get("idle")
        stuck = await client.get("stuck")

    assert idle.text.count('"n"') == 2
    assert (stuck.status_code, stuck.json()["detail"]["code"]) == (503, "request_timeout")


async def test_an_mcp_tool_collects_a_stream(probe: Probe) -> None:
    async with probe.serve():
        async with probe.api.mcp.client("default") as mcp:
            counted = await mcp.call_tool("tick_on_loop", {"count": 2})
            late = await mcp.call_tool("tick_late", {}, raise_on_error=False)

    assert counted.data == {
        "result": [{"n": 1, "worker": probe.pooled}, {"n": 2, "worker": probe.pooled}]
    }
    assert late.is_error
