"""Streams keep flowing on a network interface that refuses UDP segmentation offload.

Some interfaces, such as the one of the Android emulator, answer a segmented send with ``EIO``. With
iroh 1.4 an open connection then kept building segmented sends, so every message of more than one
packet waited until the connection was replaced.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SHIM = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <sys/socket.h>

static int refused = 0;

/* SOL_UDP is 17 and UDP_SEGMENT is 103 on Linux. */
ssize_t sendmsg(int fd, const struct msghdr *message, int flags) {
    static ssize_t (*real)(int, const struct msghdr *, int) = NULL;
    if (real == NULL) real = dlsym(RTLD_NEXT, "sendmsg");
    struct msghdr *header = (struct msghdr *)message;
    for (struct cmsghdr *c = CMSG_FIRSTHDR(header); c != NULL; c = CMSG_NXTHDR(header, c)) {
        if (c->cmsg_level == 17 && c->cmsg_type == 103) {
            if (refused++ == 0) fputs("segmented send refused\n", stderr);
            errno = EIO;
            return -1;
        }
    }
    return real(fd, message, flags);
}
"""

_EXCHANGE = """
import asyncio
import os

from stackemic.adapters.iroh import Iroh

ALPN = b"segmentation/1"
SIZE = 3000


async def answer(stream):
    await stream.read_exact(SIZE)
    await stream.send(b"ok")
    await stream.finish()


async def serve(connection):
    async with asyncio.TaskGroup() as group:
        while True:
            group.create_task(answer(await connection.accept_stream()))


async def ask(connection):
    stream = await connection.open_stream()
    await stream.send(b"x" * SIZE)
    await stream.finish()
    assert await stream.read_exact(2) == b"ok"


async def main():
    transport = Iroh(bind_address="127.0.0.1:0")
    server = await transport.bind(secret_key=os.urandom(32), alpns=[ALPN])
    client = await transport.bind(secret_key=os.urandom(32), alpns=[ALPN])
    dialing = asyncio.create_task(client.connect(server.address(), ALPN))
    serving = asyncio.create_task(serve(await server.accept()))
    connection = await dialing
    results = await asyncio.gather(
        *(asyncio.wait_for(ask(connection), 5) for _ in range(20)), return_exceptions=True
    )
    print("answered", sum(result is None for result in results))
    serving.cancel()
    await client.close()
    await server.close()


asyncio.run(main())
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the shim replaces a Linux system call wrapper")
def test_streams_flow_when_the_interface_refuses_segmented_sends(tmp_path: Path) -> None:
    compiler = shutil.which("cc")
    if compiler is None:
        pytest.skip("the shim needs a C compiler")
    source = tmp_path / "shim.c"
    source.write_text(_SHIM, encoding="utf-8")
    shim = tmp_path / "shim.so"
    subprocess.run([compiler, "-shared", "-fPIC", "-o", shim, source, "-ldl"], check=True)

    result = subprocess.run(
        [sys.executable, "-c", _EXCHANGE],
        env={**os.environ, "LD_PRELOAD": str(shim)},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "segmented send refused" in result.stderr
    assert result.stdout.strip() == "answered 20"
