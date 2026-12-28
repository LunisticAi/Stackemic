"""An installed application with worker pools: its runtime, its command line, and its status.

The application is an installed src-layout distribution. Each command is a new process, as in a
terminal, and the live page is a WebSocket client of the running application.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    stop_application_runtime,
)
from stackemic.runtime.application_service.paths import service_log_file
from websockets.asyncio.client import connect

from ._supervisor import cli

pytestmark = pytest.mark.e2e

_WAIT_SECONDS = 60.0

_APP = """
import os
from pathlib import Path

from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.live import LiveMessage
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.websocket import WEBSOCKET, WebSocketConnection


class Order(Stack(BaseModel)):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String)

    @POST("add")
    def add(self, title: str) -> dict:
        Session.add(Order(title=title))
        return {"title": title, "pid": os.getpid()}

    @GET("titles")
    def titles(self) -> dict:
        rows = Session.query(Order).order_by(Order.id).all()
        return {"titles": [row.title for row in rows], "pid": os.getpid()}

    @WEBSOCKET("feed", message_type=LiveMessage)
    async def feed(self, websocket: WebSocketConnection, topics: list[str]):
        await self.live.stream(websocket, topics)


api = Stackemic(
    "APP_NAME",
    stacks=[Order],
    prefix="/api",
    mode="dev",
    database=SQLite(os.environ["ORDERS_DATABASE"]),
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter(), TyperAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
"""

_CLI = """
from PACKAGE.app import api

cli = api.typer.application(endpoints=["Order.add", "Order.titles"])
"""

_WORKERS = """
from PACKAGE.app import api

api.workers.pool("orders", endpoints=["Order.*"], processes=2)
"""


@dataclass(frozen=True)
class _Installed:
    name: str
    workspace: Path

    def run(self, *arguments: str) -> str:
        """Run the installed command of the application, as its console script does."""

        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from stackemic.adapters.cli.launcher import main; sys.exit(main())",
                "--app",
                self.name,
                *arguments,
            ],
            cwd=self.workspace,
            capture_output=True,
            text=True,
            timeout=_WAIT_SECONDS,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def status(self) -> dict[str, Any]:
        return cli("runtime", "status", self.name, env=os.environ)


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Installed]:
    suffix = uuid.uuid4().hex[:12]
    name, package = f"orders-{suffix}", f"orders_{suffix}"
    site = tmp_path / "site"
    distribution = site / f"{package}-1.0.dist-info"
    files = {
        site / package / "__init__.py": "",
        site / package / "app.py": _APP.replace("APP_NAME", name),
        site / package / "cli.py": _CLI.replace("PACKAGE", package),
        site / package / "workers.py": _WORKERS.replace("PACKAGE", package),
        distribution / "METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n",
        distribution / "entry_points.txt": (
            f"[stackemic.apps]\n{name} = {package}.app:api\n"
            f"[stackemic.adapter-applications]\n{len(name)}-{name}.cli = {package}.cli:cli\n"
        ),
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (distribution / "RECORD").write_text(
        "".join(f"{path.relative_to(site).as_posix()},,\n" for path in files), encoding="utf-8"
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    paths = [str(site), *filter(None, [os.environ.get("PYTHONPATH")])]
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("ORDERS_DATABASE", str(tmp_path / "orders.db"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    yield _Installed(name, workspace)


async def test_a_command_and_a_pool_write_reach_the_same_live_page(installed: _Installed) -> None:
    client = ApplicationRuntimeClient(app_name=installed.name, workspace=installed.workspace)
    processes: list[psutil.Process] = []
    try:
        ready = await asyncio.to_thread(client.ensure_running)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = int(candidate.getsockname()[1])
        await asyncio.to_thread(
            client.acquire_asgi_listener, "127.0.0.1", port, timeout_seconds=30.0
        )
        service = psutil.Process(ready["pid"])

        async with (
            asyncio.timeout(_WAIT_SECONDS * 2),
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}/api/orders", timeout=_WAIT_SECONDS
            ) as http,
            connect(
                f"ws://127.0.0.1:{port}/api/orders/feed?topics=%5B%22tables.orders%22%5D"
            ) as page,
        ):
            assert json.loads(await page.recv())["kind"] == "reset"
            command = await asyncio.to_thread(installed.run, "order", "add", "--title", "terminal")
            from_command = json.loads(await page.recv())
            posted = await http.post("/add", json={"title": "browser"})
            from_pool = json.loads(await page.recv())
            answers = await asyncio.gather(*(http.get("/titles") for _ in range(16)))
            listed = await asyncio.to_thread(installed.run, "order", "titles")
        status = await asyncio.to_thread(installed.status)
        processes = [service, *service.children(recursive=True)]
    except AssertionError as exc:
        log = service_log_file(client.home)
        raise AssertionError(f"{exc}\n{log.read_text(errors='replace')[-6000:]}") from exc
    finally:
        await asyncio.to_thread(
            stop_application_runtime, installed.name, timeout_seconds=30.0, client=client
        )

    assert "terminal" in command
    assert posted.status_code == 201, posted.text
    assert [event["data"]["operation"] for event in (from_command, from_pool)] == ["insert"] * 2
    assert from_command["key"] != from_pool["key"]

    pids = {answer.json()["pid"] for answer in answers}
    assert all(answer.json()["titles"] == ["terminal", "browser"] for answer in answers)
    assert "terminal" in listed and "browser" in listed
    assert service.pid not in pids

    pool = status["worker_pools"]["orders"]
    assert status["status"] == "active"
    assert (pool["idle"], pool["queued"], pool["restarted_total"]) == (2, 0, 0), pool
    assert pids <= {process.pid for process in processes}

    _, alive = await asyncio.to_thread(psutil.wait_procs, processes, 30)
    assert not alive
