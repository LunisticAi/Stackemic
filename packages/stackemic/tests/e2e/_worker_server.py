"""A real server, started with ``stackemic run``, for the tests of worker pools."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, TypeVar

import httpx
import psutil
import pytest
from stackemic.runtime.application_service.paths import ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY

WAIT_SECONDS = 60.0
_S = TypeVar("_S", bound="WorkerServer")


class WorkerServer:
    """One server process in ``directory``, with the pools of ``workers`` or without a pool."""

    #: A path that answers as soon as the server is ready.
    ready_path = "/api/ready"
    #: Headers of every caller.
    headers: dict[str, str] = {}
    #: Texts that no log may show.
    secrets: tuple[str, ...] = ()

    def __init__(self, directory: Path, app: str, workers: str | None, *options: str) -> None:
        self.directory = directory
        self.pooled = workers is not None
        self.log = directory / "server.log"
        (directory / "app.py").write_text(app, encoding="utf-8")
        if workers is not None:
            (directory / "workers.py").write_text(workers, encoding="utf-8")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = int(listener.getsockname()[1])
        with self.log.open("wb") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "stackemic.tooling.cli", "run", "app:app"]
                + ["--port", str(self.port), *options],
                cwd=directory,
                env={
                    **os.environ,
                    "PYTHONFAULTHANDLER": "1",
                    "STACKEMIC_CACHE_DIR": str(directory / "cache"),
                    "STACKEMIC_FILES_ROOT": str(directory / "files"),
                    ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY: str(directory / "runtime"),
                },
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        self.children: set[psutil.Process] = set()

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def client(self, **headers: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.port}/api",
            timeout=WAIT_SECONDS,
            headers={**self.headers, **headers},
        )

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            assert self.process.poll() is None, self.output()
            if time.monotonic() > deadline:
                pytest.fail(f"The server is not ready.\n{self.stacks()}")
            try:
                answer = httpx.get(f"http://127.0.0.1:{self.port}{self.ready_path}")
            except httpx.TransportError:
                time.sleep(0.05)
                continue
            assert answer.is_success, answer.text
            break
        self.note_children()

    def stacks(self) -> str:
        """Stop every process with a signal that writes its stacks, and return the output."""

        self.note_children()
        for process in [self.process, *self.children]:
            process.send_signal(signal.SIGABRT)
        self.process.wait(timeout=30)
        psutil.wait_procs(self.children, timeout=30)
        return self.output()

    def note_children(self) -> None:
        self.children.update(psutil.Process(self.process.pid).children(recursive=True))

    def is_worker(self, pid: int) -> bool:
        """Whether the process is a worker. Without a pool, the server itself answers."""

        assert (pid != self.process.pid) is self.pooled, self.output()
        return pid != self.process.pid

    def lines(self, name: str) -> list[str]:
        path = self.directory / name
        return path.read_text().splitlines() if path.exists() else []

    async def until(self, name: str, text: str) -> str:
        """Return the first line of the file that ends with ``text``."""

        async with asyncio.timeout(WAIT_SECONDS):
            while True:
                for line in self.lines(name):
                    if line.endswith(text):
                        return line
                await asyncio.sleep(0.02)

    def rows(self, statement: str, *values: Any) -> list[Any]:
        with closing(sqlite3.connect(self.directory / "app.db")) as database:
            return [row[0] for row in database.execute(statement, values)]

    def stop(self) -> None:
        """Stop the server, and check that no process stays and no log shows a secret."""

        if self.process.poll() is None:
            self.note_children()
            self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=30)
            _, alive = psutil.wait_procs(self.children, timeout=30)
            assert not alive, self.output()
            for secret in self.secrets:
                assert secret not in self.output()
        finally:
            for process in [self.process, *self.children]:
                try:
                    process.kill()
                except (ProcessLookupError, psutil.NoSuchProcess):
                    pass
            self.process.wait(timeout=30)


def served(server: _S) -> Iterator[_S]:
    """Yield the server when it is ready, and stop it after the test."""

    try:
        server.wait_until_ready()
        yield server
    finally:
        server.stop()
