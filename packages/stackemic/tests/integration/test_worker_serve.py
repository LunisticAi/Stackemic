"""A spawned process loads the application, answers the main process, and ends with it."""

from __future__ import annotations

import multiprocessing
import os
import signal
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from stackemic.runtime.workers.line import WorkerLine
from stackemic.runtime.workers.process import WorkerProcess
from stackemic.runtime.workers.serve import serve_pool_worker
from stackemic.runtime.workers.source import ApplicationSource
from stackemic.runtime.workers.wire import WorkerCodec
from stackemic.workers import WorkerInfo

_APP = textwrap.dedent(
    """
    from pathlib import Path

    from stackemic import BaseModel, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column

    HERE = Path(__file__).parent


    class Note(BaseModel):
        __tablename__ = "notes"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)


    api = Stackemic(
        "serve-probe",
        stacks=[Stack(Note)],
        database=SQLite(str(HERE / "probe.db")),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        seeds={Note: [{"id": 1}]},
        seed_on_startup=True,
    )


    @api.on_start
    def started(event) -> None:
        (HERE / "started").write_text("yes")
    """
)

_RUNNERS = textwrap.dedent(
    """
    import asyncio
    import os
    import signal
    import time

    from stackemic.workers import current_worker


    async def describe(channel):
        application = channel.application
        channel.send(
            "handled",
            {
                "worker": current_worker(),
                "jobs": None if application.jobs is None else application.jobs.state.name,
                "network": application.network,
                "sigint_ignored": signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
            },
        )


    async def busy(channel):
        channel.send("handled", os.getpid())
        await asyncio.to_thread(time.sleep, 60)
    """
)


class _Main:
    """The main side of one worker."""

    def __init__(self, source: ApplicationSource, runner: Callable[..., Any]) -> None:
        connection, child = multiprocessing.get_context("spawn").Pipe()
        self.process = WorkerProcess.spawn(
            serve_pool_worker,
            (child, source, WorkerInfo("pool", "probe", 0), runner),
            name="stackemic-test-worker",
        )
        child.close()
        self.frames: list[tuple[str, tuple[Any, ...]]] = []
        self.arrived = threading.Condition()
        self.line = WorkerLine(
            connection, WorkerCodec(None), on_frame=self._frame, on_closed=lambda: None
        )
        self.line.start("stackemic-test-main")

    def _frame(self, kind: str, values: tuple[Any, ...]) -> None:
        with self.arrived:
            self.frames.append((kind, values))
            self.arrived.notify_all()

    def next(self) -> tuple[str, tuple[Any, ...]]:
        with self.arrived:
            assert self.arrived.wait_for(lambda: self.frames, timeout=60), "no frame"
            return self.frames.pop(0)

    def call(self) -> None:
        self.line.send("call", 1, None, {}, WorkerCodec(None).encode(()))

    def joined(self, seconds: float) -> bool:
        self.process.process.join(seconds)
        return not self.process.is_alive()


@pytest.fixture
def application(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ApplicationSource]:
    (tmp_path / "probe_app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "probe_runners.py").write_text(_RUNNERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield ApplicationSource(
        module_name="probe_app", path=os.path.realpath(tmp_path / "probe_app.py")
    )
    sys.modules.pop("probe_runners", None)


@pytest.fixture
def start() -> Iterator[Callable[[ApplicationSource, str], _Main]]:
    workers: list[_Main] = []

    def _start(source: ApplicationSource, runner: str) -> _Main:
        import probe_runners  # written by the application fixture

        worker = _Main(source, getattr(probe_runners, runner))
        workers.append(worker)
        return worker

    yield _start
    for worker in workers:
        worker.process.stop()
        worker.line.close()


def test_a_worker_reports_ready_and_owns_no_main_process_service(
    application, start, tmp_path: Path
) -> None:
    worker = start(application, "describe")

    first = worker.next()
    assert first == ("ready", (worker.process.pid, {})), first[1][-1]
    worker.call()
    kind, (state,) = worker.next()

    assert kind == "handled"
    assert state == {
        "worker": WorkerInfo("pool", "probe", 0),
        "jobs": None,
        "network": None,
        "sigint_ignored": True,
    }
    assert not (tmp_path / "started").exists()
    assert not (tmp_path / "probe.db").exists()
    worker.line.send("stop")
    assert worker.joined(30)
    assert worker.process.exitcode == 0


def test_a_load_failure_reports_its_text(application, start, tmp_path: Path) -> None:
    (tmp_path / "probe_app.py").write_text("raise RuntimeError('broken app')\n", encoding="utf-8")

    worker = start(application, "describe")

    kind, (summary, detail) = worker.next()
    assert kind == "load_failed"
    assert summary == "RuntimeError: broken app"
    assert "probe_app.py" in detail


def test_a_worker_refuses_another_project_root(application, start, tmp_path: Path) -> None:
    worker = start(replace(application, project_root=str(tmp_path / "elsewhere")), "describe")

    kind, (summary, _detail) = worker.next()

    assert kind == "load_failed"
    assert f"not {tmp_path / 'elsewhere'}. Set Stackemic(project_root=...)." in summary


def test_a_worker_ends_when_the_line_closes_during_a_busy_call(application, start) -> None:
    worker = start(application, "busy")
    assert worker.next()[0] == "ready"
    worker.call()
    assert worker.next()[0] == "handled"

    closed = time.monotonic()
    worker.line.close()

    assert worker.joined(10)
    assert time.monotonic() - closed < 5


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
def test_an_interrupt_does_not_stop_a_worker(application, start) -> None:
    worker = start(application, "describe")
    assert worker.next()[0] == "ready"

    os.kill(worker.process.pid, signal.SIGINT)
    worker.call()

    assert worker.next()[0] == "handled"
