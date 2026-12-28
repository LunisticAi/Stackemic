"""End-to-end start of a server with worker pools: what it reports, and what stops it."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from ._worker_server import WAIT_SECONDS, WorkerServer

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_APP = """
import os
import time
from multiprocessing import parent_process
from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.live import LiveMessage
from stackemic.websocket import WEBSOCKET, WebSocketConnection

HERE = Path(__file__).parent
ROOT = HERE
IN_WORKER = parent_process() is not None
# START


class Page(Stack(BaseModel)):
    @GET("where", auth=False)
    def where(self) -> dict:
        return {"pid": os.getpid()}

    @GET("other", auth=False)
    def other(self) -> dict:
        return {"pid": os.getpid()}

    @GET("watched", auth=False, watcher="settings.json")
    def watched(self) -> dict:
        return {"pid": os.getpid()}

    @WEBSOCKET("feed", auth=False, message_type=LiveMessage)
    async def feed(self, websocket: WebSocketConnection, topics: list[str]):
        await self.live.stream(websocket, topics)


api = Stackemic(
    "worker-startup-e2e",
    stacks=[Page],
    prefix="/api",
    mode="dev",
    project_root=ROOT,
    database=SQLite(DATABASE),
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter()],
)
app = api.app
# END
"""

_IMPORT = "from app import api\n\n"
_POOL = 'api.workers.pool("pages", endpoints=["Page.*"], processes=2)\n'


class _Server(WorkerServer):
    ready_path = "/api/page/where"

    def __init__(
        self,
        directory: Path,
        workers: str | None = _IMPORT + _POOL,
        *,
        database: str = 'str(HERE / "app.db")',
        start: str = "",
        end: str = "",
    ) -> None:
        (directory / "settings.json").write_text("{}", encoding="utf-8")
        app = _APP.replace("DATABASE", database).replace("# START", start).replace("# END", end)
        super().__init__(directory, app, workers)

    def refusal(self) -> str:
        """Wait until the server refuses to start, and return its output."""

        self.note_children()
        assert self.process.wait(timeout=WAIT_SECONDS) != 0, self.output()
        assert "Traceback" not in self.output().split("Error:")[-1]
        return self.output()

    def report(self) -> dict[str, Any]:
        """Return the startup report, which is one JSON line without a terminal."""

        (line,) = (text for text in self.output().splitlines() if "startup_report" in text)
        return dict(json.loads(line))

    def where(self, path: str = "where") -> int:
        answer = httpx.get(f"http://127.0.0.1:{self.port}/api/page/{path}", timeout=WAIT_SECONDS)
        return int(answer.raise_for_status().json()["pid"])


@pytest.fixture
def serve(tmp_path: Path) -> Iterator[Callable[..., _Server]]:
    servers: list[_Server] = []

    def start(*args: str | None, **options: str) -> _Server:
        servers.append(_Server(tmp_path, *args, **options))
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


def test_the_report_names_the_pools_and_the_other_endpoints(serve: Callable[..., _Server]) -> None:
    server = serve()
    server.wait_until_ready()

    report = server.report()
    assert report["workers"]["running"] is True
    assert report["workers"]["pools"] == [{"name": "pages", "processes": 2, "endpoints": 2}]
    assert report["workers"]["streams"] == []
    (notice,) = report["notices"]
    assert notice["code"] == "worker_routes_in_main_process"
    assert "/page/feed" in notice["message"] and "/page/watched" in notice["message"]
    assert server.where() != server.process.pid
    assert server.where("watched") == server.process.pid


def test_an_application_without_the_file_has_no_pool(serve: Callable[..., _Server]) -> None:
    server = serve(None)
    server.wait_until_ready()

    assert server.where() == server.process.pid
    assert server.report()["workers"] is None


def test_a_database_in_memory_turns_the_pools_off(serve: Callable[..., _Server]) -> None:
    server = serve(database='":memory:"')
    server.wait_until_ready()

    assert server.where() == server.process.pid
    assert [item["code"] for item in server.report()["notices"]][:1] == [
        "worker_pools_off_in_memory"
    ]


@pytest.mark.parametrize(
    ("workers", "message"),
    [
        (_IMPORT, "declares no pool"),
        (_IMPORT + _POOL + _POOL, "is declared twice"),
        (_IMPORT + _POOL + _POOL.replace("pages", "again"), "is in worker pool 'pages'"),
        (_IMPORT + _POOL.replace('"pages"', '""'), "needs a non-empty name"),
        (_IMPORT + _POOL.replace("processes=2", "processes=0"), "processes must be at least 1"),
        (_IMPORT + _POOL.replace("=2", "=2, queue_limit=-1"), "queue_limit must be 0 or more"),
        (
            _IMPORT + _POOL.replace("=2", "=2, start_timeout_seconds=0"),
            "start_timeout_seconds must be positive",
        ),
        (_IMPORT + _POOL.replace("Page.*", "Absent.*"), "Absent"),
        (_IMPORT + _POOL.replace("Page.*", "Page.feed"), "is a WebSocket route"),
        (_IMPORT + _POOL.replace("Page.*", "Page.watched"), "declares file watchers"),
        (_IMPORT + _POOL.replace('["Page.*"]', "[]"), "pages"),
        (
            _IMPORT + _POOL.replace('["Page.*"]', '{"Page.where": {"name": "x"}}'),
            "accepts no options",
        ),
        (_IMPORT + "raise RuntimeError('wrong file')\n", "wrong file"),
        ("from app import absent\n", "absent"),
    ],
)
def test_a_wrong_file_stops_the_server(
    serve: Callable[..., _Server], tmp_path: Path, workers: str, message: str
) -> None:
    assert message in serve(workers).refusal()
    assert not (tmp_path / "app.db").exists()


def test_a_pool_belongs_in_its_file(serve: Callable[..., _Server]) -> None:
    assert "Declare pools in workers.py" in serve(None, end=_POOL).refusal()


def test_a_symbolic_link_is_refused(serve: Callable[..., _Server], tmp_path: Path) -> None:
    (tmp_path / "real.py").write_text(_IMPORT + _POOL, encoding="utf-8")
    (tmp_path / "workers.py").symlink_to(tmp_path / "real.py")

    assert "must be a regular file" in serve(None).refusal()


@pytest.mark.parametrize(
    ("start", "message"),
    [
        ("if IN_WORKER: raise RuntimeError('only here')", "RuntimeError: only here"),
        ("if IN_WORKER: raise SystemExit('no worker')", "SystemExit: no worker"),
        ("if IN_WORKER: os._exit(4)", "the worker process stopped while it started"),
        ("if IN_WORKER: time.sleep(60)", "no answer in 5 s"),
        ("if IN_WORKER: ROOT = HERE / 'cache'", "The project root of a worker is"),
    ],
)
def test_a_worker_that_does_not_start_stops_the_server(
    serve: Callable[..., _Server], start: str, message: str
) -> None:
    server = serve(_IMPORT + _POOL.replace("=2", "=2, start_timeout_seconds=5"), start=start)

    output = server.refusal()
    assert "Worker pool 'pages' did not start" in output
    assert message in output
