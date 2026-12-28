from __future__ import annotations

import json
import socket
import stat
from pathlib import Path

import pytest
from stackemic.runtime.application_service.endpoint import (
    RuntimeEndpointError,
    bind_runtime_endpoint,
    observe_runtime_endpoint,
)
from stackemic.runtime.application_service.paths import service_endpoint_file


def test_runtime_endpoint_reuses_stable_port(tmp_path: Path) -> None:
    first = bind_runtime_endpoint(tmp_path)
    first_port = first.getsockname()[1]
    first.close()

    second = bind_runtime_endpoint(tmp_path)
    try:
        assert second.getsockname()[1] == first_port
        assert json.loads(service_endpoint_file(tmp_path).read_text(encoding="utf-8")) == {
            "host": "127.0.0.1",
            "port": first_port,
        }
        assert stat.S_IMODE(service_endpoint_file(tmp_path).stat().st_mode) == 0o600
    finally:
        second.close()


def test_runtime_endpoint_rotates_stale_occupied_port(tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stale:
        stale.bind(("127.0.0.1", 0))
        stale.listen()
        stale_port = stale.getsockname()[1]
        service_endpoint_file(tmp_path).write_text(
            json.dumps({"host": "127.0.0.1", "port": stale_port}),
            encoding="utf-8",
        )
        service_endpoint_file(tmp_path).chmod(0o600)

        bound = bind_runtime_endpoint(tmp_path)

    try:
        assert bound.getsockname()[1] != stale_port
        endpoint = json.loads(service_endpoint_file(tmp_path).read_text(encoding="utf-8"))
        assert endpoint == {"host": "127.0.0.1", "port": bound.getsockname()[1]}
    finally:
        bound.close()


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "not-json",
        json.dumps({"host": "0.0.0.0", "port": 1234}),
        json.dumps({"host": "127.0.0.1", "port": 0}),
        json.dumps({"host": "127.0.0.1", "port": True}),
    ],
)
def test_runtime_endpoint_rejects_malformed_metadata(payload: str, tmp_path: Path) -> None:
    service_endpoint_file(tmp_path).write_text(payload, encoding="utf-8")
    service_endpoint_file(tmp_path).chmod(0o600)

    with pytest.raises(RuntimeEndpointError) as raised:
        observe_runtime_endpoint(tmp_path, timeout_seconds=0.01)

    assert raised.value.code == "application_runtime_endpoint_metadata_invalid"
    assert raised.value.endpoint_state == "malformed"


def test_runtime_endpoint_rejects_unsafe_metadata(tmp_path: Path) -> None:
    service_endpoint_file(tmp_path).write_text(
        json.dumps({"host": "127.0.0.1", "port": 1234}),
        encoding="utf-8",
    )
    service_endpoint_file(tmp_path).chmod(0o644)

    with pytest.raises(RuntimeEndpointError) as raised:
        observe_runtime_endpoint(tmp_path, timeout_seconds=0.01)

    assert raised.value.code == "application_runtime_endpoint_metadata_invalid"
    assert raised.value.endpoint_state == "unsafe"
