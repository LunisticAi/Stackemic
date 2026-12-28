"""Pool workers follow the Factory revision of the main process."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import signal
import sys
import textwrap
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.runtime.workers.source import load_worker_pools

_APP = textwrap.dedent(
    """
    import json
    import os
    from pathlib import Path
    from types import SimpleNamespace

    from stackemic import GET, BaseModel, Factory, Stack, Stackemic
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.runtime.workers.wire import _graph_classes
    from stackemic.workers import current_worker

    HERE = Path(__file__).parent


    class Source:
        def __init__(self, slug: str) -> None:
            self.slug = slug
            self.name = slug.capitalize()

        def __setstate__(self, state) -> None:
            if state["slug"] == "torn" and current_worker() is not None:
                raise ValueError("this worker cannot read the revision")
            self.__dict__.update(state)


    class Catalog(Factory, refreshable=True):
        def load(self):
            names = json.loads((HERE / "catalog.json").read_text())
            return SimpleNamespace(entries=[Source(name) for name in names])

        for entry in data.entries:

            class Entry(Stack(BaseModel)):
                __name__ = f"{entry.name}Entry"

                @GET(f"entries/{entry.slug}", auth=False)
                def read(self) -> dict:
                    return {"entry": entry.slug, "pid": os.getpid()}

                @GET(f"entries/{entry.slug}/same", auth=False)
                def same(self, kind=None) -> dict:
                    return {"same": kind is entry_class(entry.slug), "pid": os.getpid()}


    def entry_class(slug: str) -> type:
        # No import names a class that a Factory makes.
        classes = {cls.__name__: cls for cls in _graph_classes(api).values()}
        return classes[f"{slug.capitalize()}Entry"]


    class Plain(Stack(BaseModel)):
        @GET("plain", auth=False)
        def plain(self) -> dict:
            return {"pid": os.getpid()}


    api = Stackemic(
        "factory-probe",
        stacks=[Plain],
        factories=[Catalog],
        adapters=[StarletteAdapter()],
        database=SQLite(str(HERE / "app.db")),
        mode="dev",
        project_root=HERE,
        prefix="/api",
        schema_management={"mode": "bootstrap"},
    )
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("catalog", endpoints=ENDPOINTS, processes=1)
    """
)


class Probe:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.api: Any = None
        self.module: Any = None

    def catalog(self, *names: str) -> None:
        (self.directory / "catalog.json").write_text(json.dumps(names), encoding="utf-8")

    def select(self, *endpoints: str) -> None:
        (self.directory / "workers.py").write_text(
            _WORKERS.replace("ENDPOINTS", repr(list(endpoints))), encoding="utf-8"
        )

    async def refresh(self, *names: str) -> None:
        self.catalog(*names)
        receipt = await self.api.factories.refresh(self.module.Catalog)
        assert receipt.changed

    def restarted(self) -> int:
        return self.api.workers.snapshot()["catalog"]["restarted_total"]

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[httpx.AsyncClient]:
        self.module = importlib.import_module("app")
        api = self.api = self.module.api
        async with application_lifespan_for(api).lifespan(api.app):
            load_worker_pools(api)
            await api.workers.start()
            try:
                transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://probe/api/"
                ) as client:
                    yield client
            finally:
                await api.workers.stop()


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Probe]:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    probe = Probe(tmp_path)
    probe.catalog("alpha")
    probe.select("Catalog.*")
    yield probe
    sys.modules.pop("app", None)


def _entry(probe: Probe, client: httpx.AsyncClient, name: str) -> Any:
    path = next(
        route.path for route in probe.api.config.iter_routes() if route.path.endswith(f"/{name}")
    )
    return client.get(f"http://probe{path}")


async def test_a_refresh_adds_and_removes_the_endpoints_of_a_pool(probe: Probe) -> None:
    async with probe.serve() as client:
        first = (await _entry(probe, client, "alpha")).json()
        removed = next(r.path for r in probe.api.config.iter_routes() if r.path.endswith("/alpha"))
        await probe.refresh("alpha", "beta")
        # The worker uses the data of the main process: it does not load again.
        probe.catalog("other")
        added = (await _entry(probe, client, "beta")).json()
        kept = (await _entry(probe, client, "alpha")).json()
        await probe.refresh("beta")
        gone = await client.get(f"http://probe{removed}")
        restarted = probe.restarted()

    assert first == kept == {"entry": "alpha", "pid": first["pid"]}
    assert added == {"entry": "beta", "pid": first["pid"]}
    assert first["pid"] != os.getpid()
    assert gone.status_code == 404
    assert restarted == 0


async def test_a_class_of_the_new_revision_crosses_to_the_worker(probe: Probe) -> None:
    async with probe.serve():
        await probe.refresh("alpha", "beta")
        executor = probe.api._executor
        route = next(r for r in executor.config.iter_routes() if r.path.endswith("/beta/same"))
        # The transport would refuse a class; only the way to the worker is under test.
        request = ExecutionRequest(
            route_spec=route, payload={"kind": probe.module.entry_class("beta")}
        )
        answer = await executor.execute(request)

    assert answer.data["same"] is True, answer.data
    assert answer.data["pid"] != os.getpid()


async def test_calls_go_on_during_refreshes(probe: Probe) -> None:
    async with probe.serve() as client:
        running = True
        answers: list[int] = []

        async def caller() -> None:
            while running:
                answers.append((await _entry(probe, client, "alpha")).status_code)

        callers = [asyncio.create_task(caller()) for _ in range(4)]
        for number in range(5):
            await probe.refresh("alpha", f"extra{number}")
            await asyncio.sleep(0.05)
        running = False
        await asyncio.gather(*callers)

    assert len(answers) > 5
    assert set(answers) == {200}


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
async def test_a_worker_that_starts_after_the_refresh_follows_it(probe: Probe) -> None:
    async with probe.serve() as client:
        first = (await _entry(probe, client, "alpha")).json()["pid"]
        await probe.refresh("alpha", "beta")
        probe.catalog("other")
        os.kill(first, signal.SIGKILL)
        deadline = time.monotonic() + 30
        while probe.restarted() == 0:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
        second = (await _entry(probe, client, "beta")).json()

    assert second["entry"] == "beta"
    assert second["pid"] != first


async def test_a_worker_that_cannot_follow_is_replaced(probe: Probe) -> None:
    async with probe.serve() as client:
        await probe.refresh("alpha", "torn")
        failed = await _entry(probe, client, "alpha")
        assert (failed.status_code, failed.json()["detail"]["code"]) == (
            500,
            "factory_refresh_failed",
        )
        deadline = time.monotonic() + 30
        while probe.restarted() == 0:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
        await probe.refresh("alpha", "beta")
        healed = await _entry(probe, client, "alpha")

    assert healed.status_code == 200


async def test_an_exact_selector_that_disappears_is_dropped(
    probe: Probe, caplog: pytest.LogCaptureFixture
) -> None:
    probe.catalog("alpha", "beta")
    probe.select("AlphaEntry.read", "Plain.plain")
    async with probe.serve() as client:
        with caplog.at_level(logging.WARNING):
            await probe.refresh("beta")
        plain = (await client.get("http://probe/api/plain/plain")).json()
        beta = (await _entry(probe, client, "beta")).json()
        await probe.refresh("alpha", "beta")
        alpha = (await _entry(probe, client, "alpha")).json()

    assert "AlphaEntry.read" in caplog.text
    assert plain["pid"] != os.getpid()
    assert beta["pid"] == os.getpid()
    assert alpha["pid"] == plain["pid"]
