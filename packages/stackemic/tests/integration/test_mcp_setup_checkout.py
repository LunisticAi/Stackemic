"""From a closed application in a checkout to an MCP client that calls a tool.

``stackemic mcp setup`` registers the server in Codex; a FastMCP client starts exactly the entry
that Codex would start. Only the home folder is replaced.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from ._mcp_shop import EMAIL, Shop, checkout_shop

pytestmark = pytest.mark.integration

ENTRY = "shop-support-dev"
VARIABLE = "SHOP_SUPPORT_AUTHORIZATION"


def _token(shop: Shop) -> str:
    (value,) = json.loads(shop.credential().read_text())["headers"].values()
    return value


@contextmanager
def _deployed(shop: Shop) -> Iterator[str]:
    """The application behind an HTTP address, as a server that somebody else runs."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = (shop.root / "server.log").open("w+")
    server = subprocess.Popen(
        ["uv", "run", "shop-serve", "--port", str(port)],
        cwd=shop.project,
        env=shop.env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 90
        while True:
            try:
                urllib.request.urlopen(url, timeout=5).close()
                break
            except urllib.error.HTTPError as answered:
                answered.close()
                break  # It answers.
            except OSError:
                log.seek(0)
                assert server.poll() is None, log.read()[-3000:]
                assert time.monotonic() < deadline, log.read()[-3000:]
                time.sleep(0.2)
        yield url
    finally:
        server.terminate()
        server.wait(timeout=60)
        log.close()


def test_a_closed_checkout_app_serves_the_agent_that_setup_registers(tmp_path: Path) -> None:
    with checkout_shop(tmp_path) as shop:
        first = shop.stackemic("mcp", "setup", "--agents", "codex", "--yes", "--json")

        file = shop.credential()
        token = _token(shop).split()[-1]
        assert token not in shop.codex.read_text()
        assert token not in first.stdout + first.stderr
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL

        environment = tmp_path / "shop.env"
        environment.write_text("SHOP_REGION=eu-west\n")
        environment.chmod(0o600)
        second = shop.stackemic(
            "mcp", "setup", "--agents", "codex", "--yes", "--environment-file", str(environment)
        )
        assert "still runs with its old variables" in second.stdout
        assert re.search(r"support\s+keep", second.stdout)
        assert re.search(r"codex\W+keep\W+mcp:shop-support-dev", second.stdout)

        shop.run("uv", "run", "stackemic", "runtime", "stop", "shop")
        assert asyncio.run(shop.call(ENTRY, "region"))["region"] == "eu-west"

        shop.stackemic("mcp", "remove", "--yes")
        assert shop.entry(ENTRY) is None
        assert not file.parents[1].exists()


def test_a_refused_credential_works_again_after_renew(tmp_path: Path) -> None:
    with checkout_shop(tmp_path) as shop:
        setup = ("mcp", "setup", "--agents", "codex", "--yes")
        shop.stackemic(*setup)
        first = _token(shop)

        # The password change revokes every token of the user, also the one that the agent uses.
        changed = asyncio.run(shop.call(ENTRY, "password", {"new": "second password"}))
        assert changed == {"changed": True}
        with pytest.raises(Exception) as refused:
            asyncio.run(shop.call(ENTRY, "me"))
        assert first.split()[-1] not in str(refused.value)

        # The file still looks valid, so a setup without --renew keeps it.
        assert re.search(r"support\s+keep.*--renew", shop.stackemic(*setup).stdout)
        assert _token(shop) == first
        shop.stackemic(*setup, "--renew")
        second = _token(shop)
        assert second != first
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL

        # An expired credential is replaced without --renew.
        header, body, signature = second.split()[-1].split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        old = base64.urlsafe_b64encode(json.dumps({**claims, "exp": 1_000_000_000}).encode())
        expired = f"{header}.{old.decode().rstrip('=')}.{signature}"
        file = shop.credential()
        file.write_text(file.read_text().replace(second.split()[-1], expired))
        assert "the old one expired on 2001-09-09" in shop.stackemic(*setup).stdout
        assert asyncio.run(shop.call(ENTRY, "me"))["email"] == EMAIL


def test_the_entry_of_a_deployed_app_calls_it_over_http(tmp_path: Path) -> None:
    with checkout_shop(tmp_path) as shop:
        shop.stackemic("mcp", "setup", "--agents", "codex", "--yes")
        token = _token(shop)
        # One runtime owns the database: the server replaces the local one.
        shop.run("uv", "run", "stackemic", "runtime", "stop", "shop")

        with _deployed(shop) as url:
            result = shop.stackemic("mcp", "setup", "--agents", "codex", "--yes", "--url", url)

            entry = shop.entry(ENTRY)
            assert entry is not None
            assert "command" not in entry
            assert entry["url"].startswith(url)
            assert f'Set {VARIABLE} to "Bearer <token>"' in result.stdout
            assert token.split()[-1] not in shop.codex.read_text() + result.stdout + result.stderr

            answer = asyncio.run(shop.call(ENTRY, "me", variables={VARIABLE: token}))
            assert answer["email"] == EMAIL
            with pytest.raises(Exception, match="401|[Uu]nauthor|[Aa]uthenticat"):
                asyncio.run(shop.call(ENTRY, "me"))

        shop.stackemic("mcp", "remove", "--yes")
        assert shop.entry(ENTRY) is None
