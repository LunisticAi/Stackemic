"""The process parts that CLI workers and worker pools share."""

from __future__ import annotations

import importlib
import multiprocessing
import signal
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from stackemic.runtime.workers import process as process_module
from stackemic.runtime.workers.process import WorkerProcess
from stackemic.workers import current_worker

# A spawned process imports its target by module name, so the targets live in a real module.
_TARGETS = """
import signal
import time


def wait_for_end(connection):
    connection.send("ready")
    time.sleep(60)


def ignore_stop_signal(connection):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    connection.send("ready")
    time.sleep(60)
"""


@pytest.fixture
def start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str], WorkerProcess]]:
    (tmp_path / "worker_targets.py").write_text(_TARGETS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    workers: list[WorkerProcess] = []

    def _start(target: str) -> WorkerProcess:
        parent, child = multiprocessing.get_context("spawn").Pipe()
        targets = importlib.import_module("worker_targets")
        worker = WorkerProcess.spawn(
            getattr(targets, target), (child,), name="stackemic-test-worker"
        )
        workers.append(worker)
        child.close()
        assert parent.poll(30)
        assert parent.recv() == "ready"
        parent.close()
        return worker

    yield _start
    for worker in workers:
        worker.process.kill()
        worker.process.join(10)
    sys.modules.pop("worker_targets", None)


def test_a_process_stops_within_the_grace(start) -> None:
    worker = start("wait_for_end")

    started = time.monotonic()
    worker.stop()

    assert not worker.is_alive()
    assert time.monotonic() - started < process_module.STOP_GRACE_SECONDS
    assert worker.exitcode == -signal.SIGTERM


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
def test_a_process_that_ignores_the_stop_signal_is_killed(
    start, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_module, "STOP_GRACE_SECONDS", 0.2)
    worker = start("ignore_stop_signal")

    worker.stop()

    assert not worker.is_alive()
    assert worker.exitcode == -signal.SIGKILL


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
def test_a_stop_request_does_not_wait(start) -> None:
    worker = start("ignore_stop_signal")

    started = time.monotonic()
    worker.request_stop()

    assert time.monotonic() - started < 1.5
    assert worker.is_alive()


def test_the_main_process_is_not_a_worker() -> None:
    assert current_worker() is None
