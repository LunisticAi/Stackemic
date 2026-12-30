"""The garbage collector can run on a thread of iroh that holds the lock of a connection."""

from __future__ import annotations

import subprocess
import sys

import pytest

# A process that locks up cannot fail its own test, so the traffic runs in another one.
TRAFFIC = """
import asyncio, gc, os, time
from stackemic.adapters.iroh import Iroh

class Cycle:
    def __init__(self, stream):
        self.me, self.stream = self, stream  # only the garbage collector drops the stream

async def main():
    transport = Iroh(bind_address="127.0.0.1:0")
    first = await transport.bind(secret_key=os.urandom(32), alpns=[b"x"])
    second = await transport.bind(secret_key=os.urandom(32), alpns=[b"x"])
    client, server = await asyncio.gather(first.connect(second.address(), b"x"), second.accept())

    async def answer(stream):
        await stream.send(await stream.read(100))
        await stream.finish()
        Cycle(stream)

    async def serve():
        while True:
            answers.add(asyncio.create_task(answer(await server.accept_stream())))

    async def ask():
        stream = await client.open_stream()
        await stream.send(b"ping")
        await stream.finish()
        assert await stream.read(100) == b"ping"
        Cycle(stream)

    answers = set()
    serving = asyncio.create_task(serve())
    gc.set_threshold(20, 2, 2)
    end = time.monotonic() + 3
    while time.monotonic() < end:
        await asyncio.gather(*(ask() for _ in range(20)))
    print("done", flush=True)
    os._exit(0)

asyncio.run(main())
"""


@pytest.mark.integration
def test_streams_that_the_garbage_collector_drops_do_not_lock_the_process() -> None:
    result = subprocess.run(
        [sys.executable, "-c", TRAFFIC], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.stdout.strip() == "done", result.stderr
