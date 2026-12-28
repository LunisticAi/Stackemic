"""Many callers at the same time, with every kind of ending, on one real server.

Each call carries its own number and tenant. An answer must hold the number and the tenant of its
own call, and the database must hold exactly the rows of the calls that said so.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from ._worker_server import WAIT_SECONDS, WorkerServer, served

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_CALLS = 600
_CALLERS = 24
_PROCESSES = 3

_APP = """
import asyncio
import os
import threading
import time
from pathlib import Path

from stackemic import GET, POST, STREAM, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.errors import NotFoundError
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, mapped_column

HERE = Path(__file__).parent


def answer(number: int) -> dict:
    return {"number": number, "tenant": current_tenant(), "pid": os.getpid()}


class Call(Stack(BaseModel)):
    __tablename__ = "calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)

    @GET("read")
    def read(self, number: int, seconds: float) -> dict:
        time.sleep(seconds)
        return answer(number)

    @GET("aread")
    async def aread(self, number: int, seconds: float) -> dict:
        await asyncio.sleep(seconds)
        return answer(number)

    @POST("write")
    def write(self, number: int, fail: bool = False) -> dict:
        Session.add(Call(number=number))
        Session.flush()
        if fail:
            raise NotFoundError(f"call {number}")
        return answer(number)

    # These calls sleep about as long as their deadline, so both sides can see it first.
    @POST("late", resilience={"timeout_seconds": 0.3})
    def late(self, number: int, seconds: float) -> dict:
        time.sleep(seconds)
        Session.add(Call(number=number))
        return answer(number)

    @POST("alate", resilience={"timeout_seconds": 0.3})
    async def alate(self, number: int, seconds: float) -> dict:
        await asyncio.sleep(seconds)
        Session.add(Call(number=number))
        return answer(number)

    @POST("crash")
    def crash(self, number: int) -> dict:
        Session.add(Call(number=number))
        Session.flush()
        os._exit(3)

    @STREAM
    @GET("stream")
    def stream(self, number: int):
        for _ in range(5):
            yield answer(number)
            time.sleep(0.005)

    @GET("state")
    def state(self) -> dict:
        state = self.request.state
        return {"plain": state.plain, "free": state.lock.acquire(blocking=False)}

    @GET("pools")
    def pools(self) -> dict:
        return api.workers.snapshot()


def authorize(route_spec, request, config) -> None:
    set_current_tenant(request.headers.get("x-tenant"))
    request.state.plain = "text"
    if request.headers.get("x-lock"):
        request.state.lock = threading.Lock()


api = Stackemic(
    "worker-mixed-load-e2e",
    stacks=[Call],
    prefix="/api",
    mode="dev",
    project_root=HERE,
    database=SQLite(str(HERE / "app.db"), journal_mode="wal", busy_timeout_seconds=20),
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter()],
    auth_policy=authorize,
    policy_defaults={"auth": {"enabled": True}},
    shutdown_timeout_seconds=1.0,
)
app = api.app
"""

_WORKERS = f"""
from app import api

api.workers.pool(
    "calls",
    endpoints=[
        "Call.read", "Call.aread", "Call.write", "Call.late", "Call.alate", "Call.crash",
        "Call.stream", "Call.state",
    ],
    processes={_PROCESSES},
)
"""


class _Server(WorkerServer):
    ready_path = "/api/calls/pools"


@pytest.fixture(params=[None, _WORKERS], ids=["main", "pool"])
def server(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[_Server]:
    yield from served(_Server(tmp_path, _APP, request.param))


async def test_every_answer_belongs_to_its_caller(server: _Server) -> None:
    chance = random.Random(20261225)
    kinds = ["read", "aread", "write", "fail", "late", "alate", "stream", "leave", "drop"]
    plan = [(number, chance.choice(kinds), chance.uniform(0.2, 0.4)) for number in range(_CALLS)]
    if server.pooled:
        # A crash without a pool would stop the server itself.
        for number in range(50, _CALLS, 100):
            plan[number] = (number, "crash", 0.0)
    stored: set[int] = set()
    outcomes: Counter[tuple[str, int]] = Counter()
    waiting = iter(plan)

    async def call(client: httpx.AsyncClient, number: int, kind: str, seconds: float) -> None:
        own = {"number": number, "tenant": f"tenant {number}"}
        headers = {"x-tenant": own["tenant"]}

        def check(answer: dict[str, object]) -> None:
            server.is_worker(int(str(answer.pop("pid"))))
            assert answer == own

        if kind in {"stream", "drop"}:
            params = {"number": number}
            async with client.stream(
                "GET", "/calls/stream", params=params, headers=headers
            ) as stream:
                assert stream.status_code == 200
                items = 0
                async for line in stream.aiter_lines():
                    if line.startswith("data:") and '"number"' in line:
                        check(json.loads(line.removeprefix("data:")))
                        items += 1
                        if kind == "drop" and items == 2:
                            break
            assert items == (2 if kind == "drop" else 5)
            outcomes[kind, 200] += 1
            return
        if kind in {"read", "aread", "leave"}:
            params = {"number": number, "seconds": 0.3 if kind == "leave" else seconds / 20}
            path = "/calls/read" if kind == "leave" else f"/calls/{kind}"
            timeout = 0.05 if kind == "leave" else WAIT_SECONDS
            try:
                response = await client.get(path, params=params, headers=headers, timeout=timeout)
            except httpx.TimeoutException:
                assert kind == "leave"
                outcomes[kind, 0] += 1
                return
        else:
            body: dict[str, object] = {"number": number}
            if kind in {"late", "alate"}:
                body["seconds"] = seconds
            if kind == "fail":
                body["fail"] = True
            path = "/calls/write" if kind == "fail" else f"/calls/{kind}"
            response = await client.post(path, json=body, headers=headers)
        outcomes[kind, response.status_code] += 1
        if response.is_success:
            check(response.json())
            if kind in {"write", "late", "alate"}:
                stored.add(number)
            return
        detail = response.json()["detail"]
        if kind == "fail":
            assert (response.status_code, detail["message"]) == (404, f"call {number}")
        elif kind == "crash":
            assert (response.status_code, detail["code"]) == (503, "worker_crashed")
        else:
            assert kind in {"late", "alate"}, response.text
            assert response.status_code == 503, response.text
            assert detail["code"] in {"request_timeout", "worker_pool_busy"}, response.text

    async def caller() -> None:
        async with server.client() as client:
            for number, kind, seconds in waiting:
                await call(client, number, kind, seconds)

    async with asyncio.timeout(WAIT_SECONDS * 3), asyncio.TaskGroup() as callers:
        for _ in range(_CALLERS):
            callers.create_task(caller())

    assert sum(outcomes.values()) == _CALLS, outcomes
    # Both endings of the calls near their deadline happened.
    assert outcomes["late", 503] and outcomes["alate", 503], outcomes
    rows = server.rows("SELECT number FROM calls ORDER BY number")
    assert rows == sorted(stored), (outcomes, set(rows) ^ stored)
    if not server.pooled:
        return
    # Every worker is free again, and each crash was replaced.
    async with asyncio.timeout(WAIT_SECONDS), server.client() as client:
        while True:
            pool = (await client.get("/calls/pools", headers={"x-tenant": "end"})).json()["calls"]
            if pool["idle"] == _PROCESSES:
                break
            await asyncio.sleep(0.05)
    assert pool["queued"] == 0
    assert pool["restarted_total"] >= outcomes["crash", 503] > 0
    server.note_children()


async def test_a_request_value_that_cannot_travel_is_refused_when_it_is_used(
    server: _Server,
) -> None:
    async with server.client(**{"x-lock": "yes"}) as client:
        used = await client.get("/calls/state")
        # The same value does not disturb a call that never reads it.
        unused = await client.get("/calls/read", params={"number": 1, "seconds": 0})

    assert unused.status_code == 200
    if server.pooled:
        assert (used.status_code, used.json()["detail"]["code"]) == (500, "unavailable_in_worker")
        assert "request.state.lock" in used.json()["detail"]["message"]
    else:
        assert used.json() == {"plain": "text", "free": True}
