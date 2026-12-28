"""A synchronous endpoint sees the context variables of its caller, as an async one does."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import pytest
from stackemic import GET, STREAM, BaseModel, Stack, Stackemic
from stackemic.core.session import Session
from stackemic.runtime.serve.execution.scope import current_execution_scope
from stackemic.tooling.testing.helpers import testing_database_for
from starlette.testclient import TestClient

CALLER: ContextVar[str] = ContextVar("test_sync_caller", default="unset")

pytestmark = pytest.mark.integration


class CallerProbe(BaseModel):
    __tablename__ = "sync_caller_probes"

    def private_sync(self) -> str:
        return CALLER.get()

    async def private_async(self) -> str:
        return CALLER.get()

    @GET("sync")
    def read_sync(self) -> str:
        return CALLER.get()

    @GET("async")
    async def read_async(self) -> str:
        return CALLER.get()

    @GET("change")
    def change_sync(self) -> str:
        CALLER.set("changed by the endpoint")
        return CALLER.get()

    @GET("session")
    def session_identity(self) -> int:
        return id(Session.get())

    @STREAM
    @GET("stream-sync")
    def stream_sync(self) -> Iterator[str]:
        yield CALLER.get()
        yield CALLER.get()

    @STREAM
    @GET("stream-async")
    async def stream_async(self) -> AsyncIterator[str]:
        yield CALLER.get()
        yield CALLER.get()


ProbeStack = Stack(CallerProbe)


def _run(tmp_path: Path, scenario: Any) -> Any:
    app = Stackemic(
        "sync-caller-context",
        stacks=[ProbeStack],
        database=testing_database_for([CallerProbe]),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
    )
    with TestClient(app.app) as client:
        return client.portal.call(scenario, app)


@pytest.mark.parametrize("method", ["read_sync", "read_async"])
def test_an_endpoint_sees_the_caller_context(tmp_path: Path, method: str) -> None:
    async def scenario(app: Stackemic) -> str:
        CALLER.set("caller")
        return await getattr(app.astack(ProbeStack), method)()

    assert _run(tmp_path, scenario) == "caller"


@pytest.mark.parametrize("method", ["stream_sync", "stream_async"])
def test_a_stream_sees_the_caller_context(tmp_path: Path, method: str) -> None:
    async def scenario(app: Stackemic) -> list[str]:
        CALLER.set("caller")
        stream = await getattr(app.astack(ProbeStack), method)()
        return [item async for item in stream]

    assert _run(tmp_path, scenario) == ["caller", "caller"]


@pytest.mark.parametrize("method", [CallerProbe.private_sync, CallerProbe.private_async])
def test_a_private_method_sees_the_caller_context(tmp_path: Path, method: Any) -> None:
    async def scenario(app: Stackemic) -> str:
        CALLER.set("caller")
        return await app._managed_execution.invoke_callable(method, {})

    assert _run(tmp_path, scenario) == "caller"


def test_a_sync_endpoint_cannot_change_the_caller_context(tmp_path: Path) -> None:
    async def scenario(app: Stackemic) -> tuple[str, str]:
        CALLER.set("caller")
        return await app.astack(ProbeStack).change_sync(), CALLER.get()

    assert _run(tmp_path, scenario) == ("changed by the endpoint", "caller")


def test_concurrent_callers_keep_their_own_context(tmp_path: Path) -> None:
    async def scenario(app: Stackemic) -> list[str]:
        async def call(name: str) -> str:
            CALLER.set(name)
            return await app.astack(ProbeStack).read_sync()

        return await asyncio.gather(*(call(f"caller-{index}") for index in range(8)))

    assert _run(tmp_path, scenario) == [f"caller-{index}" for index in range(8)]


def test_an_inherited_scope_does_not_lend_its_session(tmp_path: Path) -> None:
    """A task copies the active scope of a request, but its sync call owns a session."""

    seen: dict[str, int] = {}

    class Outer(BaseModel):
        __tablename__ = "sync_caller_outers"

        @GET("spawn")
        async def spawn(self) -> bool:
            assert current_execution_scope() is not None
            seen["request"] = id(Session.get())
            app = holder["app"]
            seen["joined"] = await app.astack(ProbeStack).session_identity()
            task = asyncio.create_task(app.astack(ProbeStack).session_identity())
            seen["task"] = await task
            return True

    outer = Stack(Outer)
    app = Stackemic(
        "sync-caller-scope",
        stacks=[ProbeStack, outer],
        database=testing_database_for([CallerProbe, Outer]),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
        mode="dev",
    )
    holder = {"app": app}
    with TestClient(app.app) as client:
        assert client.portal.call(lambda: app.astack(outer).spawn())

    assert seen["joined"] == seen["request"]
    assert seen["task"] != seen["request"]
