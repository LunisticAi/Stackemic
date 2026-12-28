"""An installed dev runtime registers its internal address, whatever its process listens on."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any
from urllib.request import urlopen

import pytest
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    stop_application_runtime,
)
from stackemic.runtime.application_service.paths import service_info_file, service_log_file
from stackemic.runtime.codegen.catalog.runtime_registry import iter_runtime_instances

from ._supervisor import explained, install_application, remove_application, wait_for

pytestmark = pytest.mark.e2e

# An application that serves its own loopback port from its start hook.
_OWN_LISTENER = """

import socket

OWN_LISTENER = socket.socket()


@api.on_start
def open_own_listener(event: RuntimeStartEvent) -> None:
    OWN_LISTENER.bind(("127.0.0.1", 0))
    OWN_LISTENER.listen()
"""


def _record(app_name: str) -> dict[str, Any] | None:
    records = [r for r in iter_runtime_instances() if r["app_name"] == app_name]
    assert len(records) <= 1, records
    return records[0] if records else None


@pytest.mark.parametrize("extra_source", ["", _OWN_LISTENER], ids=["plain", "own-listener"])
def test_a_dev_runtime_registers_its_internal_address_beside_a_public_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra_source: str
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    app = install_application(tmp_path, mode="dev", extra_source=extra_source)
    client = ApplicationRuntimeClient(app_name=app.name, workspace=tmp_path)
    try:
        ready = client.ensure_running()
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            public_port = int(candidate.getsockname()[1])
        lease = client.acquire_asgi_listener("127.0.0.1", public_port, timeout_seconds=30.0)

        with explained(app):
            record = wait_for(lambda: _record(app.name), timeout=10.0, what="the runtime record")
        service = json.loads(service_info_file(client.home).read_text(encoding="utf-8"))
        assert record["pid"] == ready["pid"] != os.getpid()
        assert record["origin"] == service["url"] != f"http://127.0.0.1:{public_port}"

        client.release_asgi_listener(lease["lease_id"], timeout_seconds=10.0)
        with urlopen(f"{record['origin']}/_stackemic/runtime", timeout=10) as response:
            assert json.loads(response.read())["pid"] == ready["pid"]

        # The internal address is not a public one: no report shows it.
        assert client.ready()["startup_report"]["http"]["url"] is None
        log = service_log_file(client.home).read_text(encoding="utf-8")
        assert "registration failed" not in log

        stop_application_runtime(app.name, timeout_seconds=30.0, client=client)
        assert _record(app.name) is None
    finally:
        stop_application_runtime(app.name, timeout_seconds=30.0, client=client)
        remove_application(app)
