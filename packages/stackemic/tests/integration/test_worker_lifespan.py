"""Worker pools start and stop with a served application."""

from __future__ import annotations

import importlib
import logging
import os
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psutil
import pytest
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.runtime.boot import assemble
from stackemic.runtime.serve.startup_report import startup_facts
from starlette.testclient import TestClient

_APP = textwrap.dedent(
    """
    import os
    from pathlib import Path

    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column

    HERE = Path(__file__).parent


    class Note(Stack(BaseModel)):
        __tablename__ = "notes"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET("pid", auth=False)
        def pid(self) -> dict:
            return {"pid": os.getpid()}

        @GET("watched", auth=False)
        def watched(self) -> dict:
            return {"watchers": str(self.watchers)}

        @GET("refreshed", auth=False)
        async def refreshed(self) -> dict:
            await self.factories.refresh(Note)
            return {}


    api = Stackemic(
        "lifespan-probe",
        stacks=[Note],
        adapters=[StarletteAdapter()],
        database=SQLite(DATABASE),
        mode="dev",
        prefix="/api",
        schema_management={"mode": "bootstrap"},
    )
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("one", endpoints=["Note.*"], processes=1)
    """
)


@pytest.fixture
def load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    def build(database: str | None = None, workers: str = _WORKERS) -> Any:
        url = database if database is not None else str(tmp_path / "app.db")
        (tmp_path / "app.py").write_text(_APP.replace("DATABASE", repr(url)), encoding="utf-8")
        (tmp_path / "workers.py").write_text(workers, encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.delitem(sys.modules, "app", raising=False)
        return importlib.import_module("app").api

    yield build
    sys.modules.pop("app", None)


def test_pools_start_and_stop_with_a_served_application(load: Callable[..., Any]) -> None:
    api = load()

    with TestClient(api.app) as client:
        worker = client.get("/api/notes/pid").json()["pid"]
        snapshot = api.workers.snapshot()
        facts = startup_facts(api)

    assert worker != os.getpid()
    assert [item["pid"] for item in snapshot["one"]["workers"]] == [worker]
    assert facts is not None
    assert facts["workers"] == {
        "running": True,
        "pools": [{"name": "one", "processes": 1, "endpoints": 3}],
        "main_only": [],
        "streams": [],
    }
    assert api.workers.snapshot() == {}
    assert not psutil.pid_exists(worker)


async def test_a_lease_starts_no_pool(load: Callable[..., Any]) -> None:
    api = load()

    async with application_lifespan_for(api).lifespan(api.app):
        assert api.workers.snapshot() == {}


def test_a_wrong_selector_stops_the_start_before_the_database(
    load: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    api = load(workers=_WORKERS.replace("Note.*", "Missing.*"))
    opened: list[Any] = []
    monkeypatch.setattr(assemble, "_initialize_runtime_io", opened.append)

    with pytest.raises(ValueError, match="Missing"):
        with TestClient(api.app):
            pass

    assert opened == []


def test_an_in_memory_database_runs_every_endpoint_in_the_main_process(
    load: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    api = load(database=":memory:")

    with caplog.at_level(logging.WARNING):
        with TestClient(api.app) as client:
            assert client.get("/api/notes/pid").json() == {"pid": os.getpid()}
            assert api.workers.snapshot() == {}
            facts = startup_facts(api)

    assert facts is not None
    assert [item["code"] for item in facts["notices"]] == ["worker_pools_off_in_memory"]
    assert sum("in memory" in record.getMessage() for record in caplog.records) == 1


@pytest.mark.parametrize("path", ["watched", "refreshed"])
def test_a_worker_has_no_watchers_and_refreshes_no_factory(
    load: Callable[..., Any], path: str
) -> None:
    api = load()

    with TestClient(api.app, raise_server_exceptions=False) as client:
        response = client.get(f"/api/notes/{path}")

    assert response.json()["detail"]["code"] == "unavailable_in_worker", response.text
