from __future__ import annotations

import json
import os
import socket
import threading
import time
import warnings
from pathlib import Path
from urllib.request import urlopen

import pytest
import uvicorn
from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.catalog.runtime_registry import load_runtime_instance
from stackemic.runtime.internal import identity as runtime_identity_module
from stackemic.runtime.internal import installed_runtime
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class RuntimeRegistryProbeItem(Stack(BaseModel)):
    __tablename__ = "runtime_registry_probe_items"

    def get(self) -> dict[str, bool]:
        return {"ok": True}


def _stackemic_with_runtime_tools(
    *,
    stacks=None,
    runtime_tools: str | dict[str, dict[str, object]] | None = "dev",
    runtime_origin: str | None = None,
) -> Stackemic:
    return Stackemic(
        "app",
        stacks=list(stacks) if stacks is not None else [RuntimeRegistryProbeItem],
        database=testing_database_for(
            list(stacks) if stacks is not None else [RuntimeRegistryProbeItem]
        ),
        project_root=Path(__file__).resolve().parents[4],
        runtime_origin=runtime_origin,
        runtime_tools=runtime_tools,
    )


def _listen_on(monkeypatch, *ports: int) -> None:
    """Declare loopback listeners: an in-process test client binds no socket."""
    monkeypatch.setattr(
        runtime_identity_module,
        "_iter_process_listener_addresses",
        lambda: iter([("127.0.0.1", port) for port in ports]),
    )


def _project_key(app: Stackemic) -> str:
    runtime_ref = getattr(app, "runtime_project_ref", None)
    return str(getattr(runtime_ref, "key", ""))


def _instance_id(app: Stackemic) -> str:
    return f"{_project_key(app)}:{os.getpid()}"


def _free_port() -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]
    except OSError as exc:
        if getattr(exc, "errno", None) in {1, 13}:
            pytest.skip("Local TCP sockets not permitted in this environment")
        raise


def _start_server(app, port: int):
    def _run_server() -> None:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                category=DeprecationWarning,
                message=".*websockets\\.legacy is deprecated.*",
            )
            warnings.filterwarnings(
                "ignore",
                category=DeprecationWarning,
                message=".*websockets\\.server\\.WebSocketServerProtocol is deprecated.*",
            )
            server.run()

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()

    deadline = time.time() + 5.0
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2)
        raise RuntimeError("uvicorn server failed to start")

    return server, thread


def test_runtime_registration_written_on_startup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools(runtime_origin="http://127.0.0.1:8000")
    _listen_on(monkeypatch, 8000)

    project_key = _project_key(app)
    assert app.runtime_project_ref is not None
    with TestClient(app.app):
        assert load_runtime_instance(project_key, _instance_id(app)) is not None
    record = load_runtime_instance(project_key, _instance_id(app))
    assert record is not None
    assert record.get("origin") == "http://127.0.0.1:8000"
    assert record.get("instance_id") == _instance_id(app)


def test_runtime_identity_endpoint_returns_sanitized_payload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools(runtime_origin="http://127.0.0.1:8001")
    _listen_on(monkeypatch, 8001)

    with TestClient(app.app, base_url="http://127.0.0.1:8001") as client:
        response = client.get("/_stackemic/runtime")

    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == 1
    assert payload["instance_id"] == _instance_id(app)
    assert payload["project_key"] == _project_key(app)
    assert payload["app_name"] == "app"
    assert payload["pid"] == os.getpid()
    assert isinstance(payload["last_seen_at"], str)
    assert "artifacts_etag" in payload
    assert "artifacts_updated_at" in payload
    assert isinstance(payload["artifacts_etag"], str)
    assert isinstance(payload["artifacts_updated_at"], str)
    assert "project_root" not in payload
    assert "origin" not in payload


def test_runtime_identity_endpoint_is_read_only_for_last_seen(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools(
        runtime_origin="http://127.0.0.1:9000",
    )
    _listen_on(monkeypatch, 9000)

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        first = client.get("/_stackemic/runtime")
        assert first.status_code == 200
        first_seen = first.json()["last_seen_at"]

        time.sleep(0.001)
        second = client.get("/_stackemic/runtime")
        assert second.status_code == 200
        assert second.json()["last_seen_at"] >= first_seen


def test_runtime_identity_endpoint_updates_last_seen_at(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools(
        runtime_origin="http://127.0.0.1:9001",
    )
    _listen_on(monkeypatch, 9001)

    with TestClient(app.app, base_url="http://127.0.0.1:9014") as client:
        first = client.get("/_stackemic/runtime")
        assert first.status_code == 200
        first_seen = first.json()["last_seen_at"]
        time.sleep(0.001)
        second = client.get("/_stackemic/runtime")
        assert second.status_code == 200

    assert second.json()["last_seen_at"] > first_seen


def test_runtime_identity_endpoint_probe_mode_does_not_update_last_seen_at(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools(
        runtime_origin="http://127.0.0.1:9002",
    )
    _listen_on(monkeypatch, 9002)
    import sys

    from stackemic.runtime.internal import artifact_surface

    # Artifact writes also refresh last_seen_at in the background, so the test checks
    # the identity endpoint's own calls instead of comparing timestamps.
    real_touch = artifact_surface.touch_runtime_instance
    endpoint_touches: list[str] = []
    endpoint_functions = {"runtime_identity_surface_response", "ensure_runtime_registration"}

    def spy_touch(**kwargs):
        caller = sys._getframe(1).f_code.co_name
        if caller in endpoint_functions:
            endpoint_touches.append(caller)
        return real_touch(**kwargs)

    monkeypatch.setattr(artifact_surface, "touch_runtime_instance", spy_touch)

    with TestClient(app.app, base_url="http://127.0.0.1:9015") as client:
        first = client.get("/_stackemic/runtime")
        assert first.status_code == 200
        assert endpoint_touches, "a plain identity request refreshes last_seen_at"
        endpoint_touches.clear()
        second = client.get("/_stackemic/runtime?probe=1")
        assert second.status_code == 200

    assert endpoint_touches == []


def test_runtime_identity_endpoint_returns_200_without_explicit_registration(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools()
    _listen_on(monkeypatch, 9013)

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/runtime")

    assert response.status_code == 200


def test_runtime_identity_endpoint_backfills_missing_registration_from_loopback_request(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools()

    project_key = _project_key(app)
    assert load_runtime_instance(project_key, _instance_id(app)) is None
    _listen_on(monkeypatch, 9011)

    with TestClient(app.app, base_url="http://127.0.0.1:9011") as client:
        response = client.get("/_stackemic/runtime")

    assert response.status_code == 200
    assert load_runtime_instance(project_key, _instance_id(app)) is not None
    record = load_runtime_instance(project_key, _instance_id(app))
    assert record is not None
    assert record.get("origin") == "http://127.0.0.1:9011"


def test_runtime_artifacts_endpoint_backfills_missing_registration_from_loopback_request(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools()

    project_key = _project_key(app)
    assert load_runtime_instance(project_key, _instance_id(app)) is None
    _listen_on(monkeypatch, 9012)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    assert load_runtime_instance(project_key, _instance_id(app)) is not None
    record = load_runtime_instance(project_key, _instance_id(app))
    assert record is not None
    assert record.get("origin") == "http://127.0.0.1:9012"


@pytest.mark.parametrize("path", ["/_stackemic/runtime", "/_stackemic/artifacts"])
def test_a_request_through_a_leased_listener_registers_the_internal_address(
    tmp_path: Path, monkeypatch, path: str
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    app = _stackemic_with_runtime_tools()
    _listen_on(monkeypatch, 9014, 9015)
    installed_runtime.bind_installed_runtime("http://127.0.0.1:9014")
    try:
        with TestClient(app.app, base_url="http://127.0.0.1:9015") as client:
            assert client.get(path).status_code == 200
    finally:
        installed_runtime.release_installed_runtime()

    record = load_runtime_instance(_project_key(app), _instance_id(app))
    assert record is not None
    assert record["origin"] == "http://127.0.0.1:9014"


def test_test_client_lifespan_does_not_register_an_unbound_origin(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    _listen_on(monkeypatch)
    app = _stackemic_with_runtime_tools(runtime_origin="http://127.0.0.1:8000")

    with TestClient(app.app):
        assert load_runtime_instance(_project_key(app), _instance_id(app)) is None
    assert load_runtime_instance(_project_key(app), _instance_id(app)) is None


def test_runtime_identity_endpoint_does_not_backfill_an_unbound_origin(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    _listen_on(monkeypatch)
    app = _stackemic_with_runtime_tools()

    with TestClient(app.app, base_url="http://127.0.0.1:9011") as client:
        response = client.get("/_stackemic/runtime?probe=1")

    assert response.status_code == 503
    assert load_runtime_instance(_project_key(app), _instance_id(app)) is None


def test_runtime_artifacts_are_served_without_a_registration(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    _listen_on(monkeypatch)
    app = _stackemic_with_runtime_tools()

    with TestClient(app.app, base_url="http://127.0.0.1:9016") as client:
        artifacts = client.get("/_stackemic/artifacts")
        view = client.get("/_stackemic/devtools/view")

    assert artifacts.status_code == 200
    assert view.status_code == 200
    assert load_runtime_instance(_project_key(app), _instance_id(app)) is None


def test_raw_uvicorn_loopback_launch_registers_runtime_without_explicit_origin(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    app = _stackemic_with_runtime_tools(stacks=[RuntimeRegistryProbeItem])

    project_key = _project_key(app)
    assert load_runtime_instance(project_key, _instance_id(app)) is None

    port = _free_port()
    server, thread = _start_server(app.app, port)
    try:
        with urlopen(f"http://127.0.0.1:{port}/_stackemic/runtime") as response:
            assert response.status == 200
            payload = json.loads(response.read().decode("utf-8"))

        deadline = time.time() + 5.0
        while (
            load_runtime_instance(project_key, _instance_id(app)) is None and time.time() < deadline
        ):
            time.sleep(0.05)
        assert load_runtime_instance(project_key, _instance_id(app)) is not None

        assert payload["instance_id"] == _instance_id(app)
        assert payload["project_key"] == project_key
        assert payload["pid"] == os.getpid()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_runtime_tools_enabled_exposes_runtime_endpoints(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("STACKEMIC_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    app = Stackemic(
        "app",
        stacks=[RuntimeRegistryProbeItem],
        database=testing_database_for([RuntimeRegistryProbeItem]),
        project_root=Path(__file__).resolve().parents[4],
        runtime_tools="dev",
    )

    assert app.runtime_tools.devtools is True
    _listen_on(monkeypatch, 9013)
    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/runtime")

    assert response.status_code == 200
    payload = response.json()
    assert payload["project_key"] == _project_key(app)
    assert payload["instance_id"] == _instance_id(app)


def test_runtime_tools_without_devtools_hides_runtime_endpoints(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("STACKEMIC_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    app = Stackemic(
        "app",
        stacks=[RuntimeRegistryProbeItem],
        database=testing_database_for([RuntimeRegistryProbeItem]),
        project_root=Path(__file__).resolve().parents[4],
        mode="prod",
        runtime_tools={"prod": {"health": True, "devtools": False, "loopback": True}},
    )

    assert app.runtime_tools.devtools is False
    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/runtime")

    assert response.status_code == 404
