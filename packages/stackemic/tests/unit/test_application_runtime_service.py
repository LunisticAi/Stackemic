from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.error import HTTPError

import httpx
import pytest
from stackemic.adapters.sdk import (
    APPLICATION_CONTEXT_ENVIRONMENT_KEYS,
    ApplicationInvocationContext,
)
from stackemic.runtime.application_service import (
    ApplicationRuntimeAddressInUse,
    ApplicationRuntimeBusy,
    ApplicationRuntimeClient,
    ApplicationRuntimeCliTimeout,
    ApplicationRuntimeError,
    ApplicationRuntimeOverloaded,
    ApplicationRuntimeStaleClient,
    ApplicationRuntimeStartupError,
    ApplicationRuntimeUnreachable,
    CliInvocation,
    RuntimeObservation,
    RuntimeStatus,
    app_registry,
    detached_service,
)
from stackemic.runtime.application_service import client as runtime_client
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.asgi import ApplicationRuntimeASGI
from stackemic.runtime.application_service.cli_scheduler import WorkspaceCliScheduler
from stackemic.runtime.application_service.cli_workers import (
    CliRequest,
    CliRunner,
    CliWorkerPool,
    run_cli_invocation,
)
from stackemic.runtime.application_service.client import ApplicationRuntimeConflict
from stackemic.runtime.application_service.coordination import StartupCoordinator, StartupState
from stackemic.runtime.application_service.database_owner import DatabaseOwnership, database_owner
from stackemic.runtime.application_service.endpoint import bind_runtime_endpoint
from stackemic.runtime.application_service.identity import (
    APPLICATION_RUNTIME_API_VERSION,
    RuntimeIdentityRelation,
    application_runtime_fingerprint,
    compare_runtime_identities,
    runtime_identity_fingerprint,
)
from stackemic.runtime.application_service.listeners import ASGIListenerManager
from stackemic.runtime.application_service.loop_monitor import EventLoopLagMonitor
from stackemic.runtime.application_service.service import ServiceLock, _LifespanFailureCapture
from stackemic.runtime.application_service.service import (
    main as service_main,
)
from stackemic.runtime.serve.live.factory_refresh import FactoryRevisionSnapshot
from stackemic.security.redaction import credential_values_from_headers, redact_credentials

from tools.test_runtime_isolation import use_account_runtime_root, use_installed_app_identity


@pytest.fixture(autouse=True)
def _installed_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    use_installed_app_identity(monkeypatch)


_RUNTIME_A = "00000000-0000-4000-8000-000000000001"
_RUNTIME_B = "00000000-0000-4000-8000-000000000002"


@pytest.fixture(autouse=True)
def _runtime_artifact_header(monkeypatch: pytest.MonkeyPatch) -> None:
    original = httpx.AsyncClient.__init__

    def initialize(client, *args, **kwargs):
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("X-Stackemic-Artifact-Identity", "fixture-fingerprint")
        original(client, *args, headers=headers, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", initialize)


class _TargetASGI:
    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        body = b"application"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _PrivateMCP:
    def __init__(self) -> None:
        self.scopes: list[dict[str, object]] = []

    async def __call__(self, scope, receive, send) -> None:
        del receive
        self.scopes.append(scope)
        body = b"private-mcp"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _CLI:
    contexts: list[ApplicationInvocationContext] = []

    def main(
        self,
        argv: list[str],
        *,
        workspace: Path,
        invocation_context: ApplicationInvocationContext,
    ) -> int:
        self.contexts.append(invocation_context)
        print(f"cli:{' '.join(argv)} workspace={workspace}")
        return 7

    def to_dict(self) -> dict[str, object]:
        return {"names": [["users", "list"]]}


class _ThreadCliRunner:
    """Run fixture CLI requests in threads; cancellation waits for the thread to end."""

    def __init__(self, stackemic: object, app_name: str) -> None:
        self.stackemic = stackemic
        self.app_name = app_name
        self.closed = False

    async def run(self, request: CliRequest) -> dict[str, object]:
        execution = asyncio.get_running_loop().run_in_executor(
            None,
            run_cli_invocation,
            self.stackemic,
            self.app_name,
            request,
        )
        try:
            await asyncio.wait((execution,))
        except asyncio.CancelledError:
            # A thread cannot be stopped, so release the workspace after it ends.
            await asyncio.wait((execution,))
            raise
        return execution.result()

    def snapshot(self) -> dict[str, int]:
        return {"processes": 0, "idle": 0, "stopped_total": 0}

    def shutdown(self) -> None:
        self.closed = True


def _runtime(
    shutdowns: list[str],
    *,
    installed_auth: str = "application-context",
    app_name: str = "shop",
    token: str = "secret",
    base_url: str = "http://127.0.0.1:1234",
    cli_runner: CliRunner | None = None,
    factory_revisions: dict[str, str] | None = None,
) -> ApplicationRuntimeASGI:
    private_mcp = _PrivateMCP()
    listeners: dict[tuple[str, int], dict[str, object]] = {}
    leases: dict[str, tuple[str, int]] = {}

    async def acquire_listener(host: str, port: int) -> dict[str, object]:
        listener = {
            "host": host,
            "port": port,
            "url": f"http://{host}:{port}",
        }
        key = (host, port)
        listeners[key] = listener
        lease_id = f"lease-{len(leases) + 1}"
        leases[lease_id] = key
        return {
            **listener,
            "lease_id": lease_id,
            "lease_timeout_seconds": 10,
        }

    async def heartbeat_listener(lease_id: str) -> dict[str, object]:
        key = leases[lease_id]
        return {
            **listeners[key],
            "lease_id": lease_id,
            "lease_timeout_seconds": 10,
        }

    async def release_listener(lease_id: str) -> bool:
        key = leases.pop(lease_id, None)
        if key is None:
            return False
        if key not in leases.values():
            listeners.pop(key, None)
        return True

    stackemic = SimpleNamespace(
        app=_TargetASGI(),
        cli=_CLI(),
        factories=SimpleNamespace(
            revisions=lambda: dict(factory_revisions or {}),
            snapshots=lambda: {
                key: FactoryRevisionSnapshot(value, b"data")
                for key, value in (factory_revisions or {}).items()
            },
        ),
        mode="prod",
        workers=SimpleNamespace(snapshot=lambda: {}),
        config=SimpleNamespace(config_hash="hash"),
        outputs={
            "fastmcp": SimpleNamespace(
                runtime_mounts=(
                    SimpleNamespace(
                        path="/_stackemic/runtime/mcp/default",
                        app=private_mcp,
                        metadata={
                            "server": "default",
                            "installed_auth": installed_auth,
                        },
                    ),
                ),
                metadata={
                    "servers": {
                        "default": {"transports": {"streamable-http": {"path": "/mcp/default"}}}
                    }
                },
            )
        },
    )
    return ApplicationRuntimeASGI(
        stackemic=stackemic,
        app_name=app_name,
        runtime_identity={
            "api_version": APPLICATION_RUNTIME_API_VERSION,
            "app_name": "shop",
            "stackemic_version": "1.0.0",
            "entry_point": "shop:create_app",
            "distribution": "shop",
            "distribution_version": "1.0.0",
        },
        runtime_fingerprint="fixture-fingerprint",
        token=token,
        base_url=base_url,
        request_shutdown=shutdowns.append,
        acquire_asgi_listener=acquire_listener,
        heartbeat_asgi_listener=heartbeat_listener,
        release_asgi_listener=release_listener,
        asgi_listeners=lambda: list(listeners.values()),
        draining_asgi_listeners=list,
        cli_scheduler=WorkspaceCliScheduler(),
        cli_runner=cli_runner or _ThreadCliRunner(stackemic, app_name),
    )


def _skip_client_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the pauses of the runtime client only.

    `time.sleep` belongs to the whole process. Without its pauses, a background thread of another
    test runs without end and takes the processor.
    """
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(monotonic=time.monotonic, time=time.time, sleep=lambda _delay: None),
    )


def test_runtime_client_sends_explicit_cli_coalescing_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    client = ApplicationRuntimeClient(app_name="shop", workspace=workspace)
    calls: list[tuple[str, str, dict[str, object]]] = []

    class _Response:
        headers = {"X-Stackemic-Invocation-ID": "a" * 32}

        def read(self) -> bytes:
            return b'{"exit_code": 0, "stdout": "", "stderr": ""}'

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        client,
        "_open_request",
        lambda method, path, payload: (
            calls.append((method, path, payload)),
            _Response(),
        )[1],
    )

    client.invoke_cli(
        ["records", "list"],
        coalescing_key="snapshot-v4",
        application="support",
    )

    assert calls[0][0:2] == ("POST", "/_stackemic/runtime/cli")
    assert calls[0][2]["coalescing_key"] == "snapshot-v4"
    assert calls[0][2]["application"] == "support"


def test_runtime_client_sends_the_caller_environment_without_runtime_variables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    client = ApplicationRuntimeClient(app_name="shop", workspace=workspace)
    calls: list[tuple[str, str, dict[str, object]]] = []

    class _Response:
        headers = {"X-Stackemic-Invocation-ID": "a" * 32}

        def read(self) -> bytes:
            return b'{"exit_code": 0, "stdout": "", "stderr": ""}'

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        client,
        "_open_request",
        lambda method, path, payload: (calls.append((method, path, payload)), _Response())[1],
    )
    monkeypatch.setenv("CALLER_PROBE", "terminal")
    monkeypatch.setenv("STACKEMIC_CALLER_PROBE", "hidden")

    client.invoke_cli(["records", "list"])
    client.invoke_cli(["records", "list"], environment={"CALLER_PROBE": "agent"})

    inherited = calls[0][2]["environment"]
    assert inherited["CALLER_PROBE"] == "terminal"
    assert not [name for name in inherited if name.startswith("STACKEMIC_")]
    assert calls[1][2]["environment"] == {"CALLER_PROBE": "agent"}


def test_runtime_client_start_cli_exposes_progress_and_preserves_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    client = ApplicationRuntimeClient(app_name="shop", workspace=workspace)
    invocation_id = "a" * 32
    calls: list[tuple[str, str, dict[str, object] | None]] = []

    class _Response:
        def __init__(self) -> None:
            self.headers = Message()
            self.headers["X-Stackemic-Invocation-ID"] = invocation_id
            self.closed = False

        def read(self) -> bytes:
            return json.dumps({"exit_code": 0, "stdout": "complete\n", "stderr": ""}).encode()

        def close(self) -> None:
            self.closed = True

    response = _Response()

    def open_request(method, path, payload=None, **_kwargs):
        calls.append((method, path, payload))
        return response

    monkeypatch.setattr(client, "_open_request", open_request, raising=False)
    monkeypatch.setattr(
        client,
        "_request",
        lambda method, path, payload=None: (
            calls.append((method, path, payload)),
            {
                "category": "status",
                "invocation_id": invocation_id,
                "queue_position": 1,
                "state": "queued",
            },
        )[1],
    )

    invocation = client.start_cli(["records", "list"], coalescing_key="revision-4", environment={})

    assert isinstance(invocation, CliInvocation)
    assert invocation.invocation_id == invocation_id
    assert invocation.status()["state"] == "queued"
    assert invocation.result() == runtime_client.CliInvocationResult(
        exit_code=0,
        stdout="complete\n",
        stderr="",
    )
    assert response.closed
    assert calls == [
        (
            "POST",
            "/_stackemic/runtime/cli",
            {
                "application_context": {"headers": {}},
                "argv": ["records", "list"],
                "coalescing_key": "revision-4",
                "environment": {},
                "queue_timeout_seconds": client.request_timeout_seconds,
                "workspace": str(workspace),
            },
        ),
        ("GET", f"/_stackemic/runtime/cli/invocations/{invocation_id}", None),
    ]


class _TimedOutResponse:
    def __init__(self) -> None:
        self.headers = {"X-Stackemic-Invocation-ID": "b" * 32}
        self.closed = False

    def read(self) -> bytes:
        raise TimeoutError("timed out")

    def close(self) -> None:
        self.closed = True


def test_runtime_client_cli_read_timeout_reports_invocation_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=120)
    response = _TimedOutResponse()
    status = {
        "category": "records",
        "execution_duration_seconds": 121.5,
        "invocation_id": "b" * 32,
        "queue_position": None,
        "queue_wait_seconds": 42.25,
        "state": "running",
    }
    monkeypatch.setattr(client, "_open_request", lambda *_args, **_kwargs: response)
    monkeypatch.setattr(client, "_request", lambda *_args, **_kwargs: status)

    with pytest.raises(ApplicationRuntimeCliTimeout) as raised:
        client.invoke_cli(["records", "sync"])

    assert raised.value.phase == "execution"
    assert raised.value.retryable is False
    assert raised.value.invocation == status
    assert str(raised.value) == (
        f"Application runtime CLI invocation {'b' * 32} sent no result within the 120 s "
        "request timeout (state running, execution 121.5 s, queue wait 42.2 s). "
        "The runtime stops the command when this client disconnects."
    )
    assert response.closed


def test_runtime_client_cli_read_timeout_survives_unavailable_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=120)
    response = _TimedOutResponse()

    def unavailable(*_args: object, **_kwargs: object) -> object:
        raise ApplicationRuntimeError("Application runtime request failed: refused")

    monkeypatch.setattr(client, "_open_request", lambda *_args, **_kwargs: response)
    monkeypatch.setattr(client, "_request", unavailable)

    with pytest.raises(ApplicationRuntimeCliTimeout) as raised:
        client.invoke_cli(["records", "sync"])

    assert raised.value.invocation is None
    assert str(raised.value) == (
        f"Application runtime CLI invocation {'b' * 32} sent no result within the 120 s "
        "request timeout (status unavailable: Application runtime request failed: refused). "
        "The runtime stops the command when this client disconnects."
    )
    assert response.closed


def test_runtime_client_reports_cli_queue_timeout_as_retryable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    invocation = {
        "cancellation_outcome": "queue_timeout",
        "invocation_id": "c" * 32,
        "queue_position": 3,
        "queue_wait_seconds": 300.02,
        "state": "expired",
    }

    class _Response:
        headers = {"X-Stackemic-Invocation-ID": "c" * 32}
        closed = False

        def read(self) -> bytes:
            return (
                b"   "
                + json.dumps(
                    {
                        "code": "application_runtime_cli_queue_timeout",
                        "error": "Application runtime CLI invocation did not start within its "
                        "300 s queue timeout.",
                        "invocation": invocation,
                        "queue_timeout_seconds": 300,
                        "retryable": True,
                    }
                ).encode()
            )

        def close(self) -> None:
            self.closed = True

    response = _Response()
    monkeypatch.setattr(client, "_open_request", lambda *_args, **_kwargs: response)

    with pytest.raises(ApplicationRuntimeCliTimeout) as raised:
        client.invoke_cli(["records", "sync"])

    assert raised.value.phase == "queue"
    assert raised.value.retryable is True
    assert raised.value.invocation == invocation
    assert str(raised.value) == (
        f"Application runtime CLI invocation {'c' * 32} did not start within its 300 s "
        "queue timeout (queue position 3, queue wait 300.0 s). Earlier commands for the "
        "same workspace held the queue. Retry the command."
    )
    assert response.closed


def test_runtime_client_start_cli_rejects_missing_invocation_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")

    class _Response:
        headers = Message()
        closed = False

        def close(self) -> None:
            self.closed = True

    response = _Response()
    monkeypatch.setattr(client, "_open_request", lambda *_args, **_kwargs: response, raising=False)

    with pytest.raises(ApplicationRuntimeError, match="invocation identifier"):
        client.start_cli(["status"])

    assert response.closed


def test_runtime_client_closed_cli_handle_does_not_retain_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")

    class _Response:
        headers = {"X-Stackemic-Invocation-ID": "a" * 32}
        closed = False

        def close(self) -> None:
            self.closed = True

    response = _Response()
    monkeypatch.setattr(client, "_open_request", lambda *_args, **_kwargs: response)

    invocation = client.start_cli(["status"])
    invocation.close()

    assert response.closed
    with pytest.raises(ApplicationRuntimeError, match="response is closed"):
        invocation.result()


def test_runtime_client_cli_handle_closes_malformed_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")

    class _Response:
        headers = {"X-Stackemic-Invocation-ID": "a" * 32}
        closed = False

        def read(self) -> bytes:
            return b"not-json"

        def close(self) -> None:
            self.closed = True

    response = _Response()
    monkeypatch.setattr(client, "_open_request", lambda *_args, **_kwargs: response)

    invocation = client.start_cli(["status"])

    with pytest.raises(ApplicationRuntimeError, match="request failed"):
        invocation.result()
    assert response.closed


def test_runtime_client_preserves_structured_cli_overload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda **_kwargs: SimpleNamespace(
            base_url="http://127.0.0.1:4321",
            token="secret",
        ),
    )
    headers = Message()
    headers["Retry-After"] = "2"
    body = BytesIO(
        json.dumps(
            {
                "code": "application_runtime_cli_overloaded",
                "error": "scheduler full",
                "queue_depth": 8,
                "retryable": True,
            }
        ).encode()
    )

    class _Opener:
        def open(self, request, timeout):
            del timeout
            raise HTTPError(request.full_url, 429, "Too Many Requests", headers, body)

    monkeypatch.setattr(runtime_client, "build_opener", lambda *_args: _Opener())

    with pytest.raises(ApplicationRuntimeOverloaded, match="scheduler full") as raised:
        client._request("POST", "/_stackemic/runtime/cli", {})

    assert raised.value.code == "application_runtime_cli_overloaded"
    assert raised.value.retryable is True
    assert raised.value.queue_depth == 8
    assert raised.value.retry_after_seconds == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("artifact_identity", [None, "wrong", "stale-fingerprint"])
@pytest.mark.parametrize("surface", ["cli", "mcp"])
async def test_workload_routes_reject_missing_wrong_or_stale_artifact_identity(
    tmp_path: Path,
    artifact_identity: str | None,
    surface: str,
) -> None:
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    headers = (
        {} if artifact_identity is None else {"X-Stackemic-Artifact-Identity": artifact_identity}
    )
    if surface == "cli":
        headers["Authorization"] = "Bearer secret"
        request = {
            "method": "POST",
            "url": "/_stackemic/runtime/cli",
            "json": {
                "argv": [],
                "workspace": str(tmp_path),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        }
    else:
        headers["X-Stackemic-Runtime-Token"] = "secret"
        request = {"method": "POST", "url": "/_stackemic/runtime/mcp/default"}

    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        if artifact_identity is None:
            del client.headers["X-Stackemic-Artifact-Identity"]
        response = await client.request(headers=headers, **request)

    assert response.status_code == 409
    assert response.json() == {"error": "runtime artifact identity mismatch"}


@pytest.mark.asyncio
async def test_runtime_control_plane_and_application_share_one_owner(tmp_path: Path) -> None:
    shutdowns: list[str] = []
    runtime = _runtime(shutdowns)
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        unauthorized = await client.get("/_stackemic/runtime/ready")
        ready = await client.get(
            "/_stackemic/runtime/ready",
            headers={"Authorization": "Bearer secret"},
        )
        command = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["users", "list"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 30,
                "application_context": {
                    "headers": {"authorization": "Bearer application-token"},
                    "request_id": "installed-cli-1",
                },
            },
        )
        commands = await client.get(
            "/_stackemic/runtime/cli/commands",
            headers={"Authorization": "Bearer secret"},
        )
        application = await client.get("/normal-route")
        shutdown = await client.post(
            "/_stackemic/runtime/shutdown",
            headers={"Authorization": "Bearer secret"},
            json={
                "runtime_id": runtime.runtime_id,
                "runtime_fingerprint": runtime.runtime_fingerprint,
                "reason": "runtime_stop",
            },
        )

    assert unauthorized.status_code == 401
    assert ready.json()["pid"] == os.getpid()
    assert "workspace" not in ready.json()
    assert ready.json()["runtime_fingerprint"] == "fixture-fingerprint"
    assert ready.json()["request_timeout_seconds"] == 30.0
    assert ready.json()["url"] == "http://127.0.0.1:1234"
    assert ready.json()["asgi_listeners"] == []
    assert ready.json()["mcp"] == {
        "runtime_servers": ["default"],
        "installed_auth": {"default": "application-context"},
        "public_endpoints": {
            "default": {
                "streamable-http": "http://127.0.0.1:1234/mcp/default",
            }
        },
    }
    assert command.json() == {
        "exit_code": 7,
        "stderr": "",
        "stdout": f"cli:users list workspace={workspace}\n",
    }
    assert commands.json() == {"names": [["users", "list"]]}
    assert application.text == "application"
    assert shutdown.json() == {"status": "shutting_down"}
    assert shutdowns == ["runtime_stop"]
    assert runtime.stackemic.cli.contexts[-1] == ApplicationInvocationContext(
        headers={"authorization": "Bearer application-token"},
        request_id="installed-cli-1",
        provenance="installed-cli",
    )


def test_cli_output_capture_is_isolated_from_other_runtime_threads(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    entered = threading.Event()
    release = threading.Event()

    class _BlockingCLI:
        def main(self, argv, *, workspace, invocation_context) -> int:
            del argv, workspace, invocation_context
            entered.set()
            assert release.wait(timeout=5)
            print("owned-cli-output")
            return 0

    stackemic = SimpleNamespace(cli=_BlockingCLI())
    result: dict[str, object] = {}

    def invoke() -> None:
        result.update(
            run_cli_invocation(
                stackemic,
                "shop",
                CliRequest(
                    argv=("status",),
                    workspace=str(tmp_path),
                    application_context={"headers": {"Authorization": "Bearer cli-secret"}},
                    environment=dict(os.environ),
                ),
            )
        )

    worker = threading.Thread(target=invoke)
    worker.start()
    assert entered.wait(timeout=5)
    print("Bearer unrelated-request-secret")
    release.set()
    worker.join(timeout=5)
    assert not worker.is_alive()

    assert result["stdout"] == "owned-cli-output\n"
    assert "unrelated-request-secret" not in json.dumps(result)
    assert "Bearer unrelated-request-secret" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_runtime_private_mcp_bridge_requires_control_token_without_implicit_capability(
    tmp_path: Path,
) -> None:
    runtime = _runtime([])
    private_mcp = runtime.stackemic.outputs["fastmcp"].runtime_mounts[0].app
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        spoofed = await client.post(
            "/_stackemic/runtime/mcp/default",
            headers={"X-Stackemic-Internal": "true"},
        )
        accepted = await client.post(
            "/_stackemic/runtime/mcp/default",
            headers={
                "X-Stackemic-Runtime-Token": "secret",
                "Authorization": "Bearer application-token",
                "X-Request-ID": "mcp-request-1",
            },
        )

    assert spoofed.status_code == 401
    assert accepted.status_code == 200
    scope = private_mcp.scopes[-1]
    assert scope["path"] == "/"
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope["headers"]
    }
    assert "x-stackemic-runtime-token" not in headers
    assert headers["authorization"] == "Bearer application-token"
    assert "stackemic_runtime_capability" not in scope["state"]


@pytest.mark.asyncio
async def test_runtime_private_mcp_bridge_mints_only_declared_runtime_capability(
    tmp_path: Path,
) -> None:
    runtime = _runtime([], installed_auth="runtime-capability")
    private_mcp = runtime.stackemic.outputs["fastmcp"].runtime_mounts[0].app
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://runtime",
    ) as client:
        accepted = await client.post(
            "/_stackemic/runtime/mcp/default",
            headers={
                "X-Stackemic-Runtime-Token": "secret",
                "X-Request-ID": "mcp-request-1",
            },
        )

    assert accepted.status_code == 200
    capability = private_mcp.scopes[-1]["state"]["stackemic_runtime_capability"]
    assert capability.app_name == "shop"
    assert capability.server == "default"
    assert capability.request_id == "mcp-request-1"


@pytest.mark.asyncio
async def test_runtime_private_mcp_bridge_public_contract_has_no_principal_capability(
    tmp_path: Path,
) -> None:
    runtime = _runtime([], installed_auth="public")
    private_mcp = runtime.stackemic.outputs["fastmcp"].runtime_mounts[0].app
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://runtime",
    ) as client:
        accepted = await client.post(
            "/_stackemic/runtime/mcp/default",
            headers={"X-Stackemic-Runtime-Token": "secret"},
        )

    assert accepted.status_code == 200
    assert "stackemic_runtime_capability" not in private_mcp.scopes[-1]["state"]


@pytest.mark.asyncio
async def test_runtime_tokens_are_scoped_and_stale_tokens_fail_after_restart(
    tmp_path: Path,
) -> None:
    original = _runtime([])
    other_scope = _runtime(
        [],
        app_name="admin",
        token="other-scope-secret",
        base_url="http://127.0.0.1:4321",
    )
    restarted = _runtime(
        [],
        token="rotated-secret",
        base_url="http://127.0.0.1:5678",
    )
    path = "/_stackemic/runtime/mcp/default"

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=original),
            base_url="http://original",
        ) as original_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=other_scope),
            base_url="http://other",
        ) as other_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted),
            base_url="http://restarted",
        ) as restarted_client,
    ):
        missing = await original_client.post(path)
        invalid = await original_client.post(
            path,
            headers={"X-Stackemic-Runtime-Token": "invalid"},
        )
        cross_scope = await original_client.post(
            path,
            headers={"X-Stackemic-Runtime-Token": "other-scope-secret"},
        )
        valid_other_scope = await other_client.post(
            path,
            headers={"X-Stackemic-Runtime-Token": "other-scope-secret"},
        )
        stale_after_restart = await restarted_client.post(
            path,
            headers={"X-Stackemic-Runtime-Token": "secret"},
        )
        rotated = await restarted_client.post(
            path,
            headers={"X-Stackemic-Runtime-Token": "rotated-secret"},
        )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert cross_scope.status_code == 401
    assert valid_other_scope.status_code == 200
    assert stale_after_restart.status_code == 401
    assert rotated.status_code == 200
    assert original.runtime_id != restarted.runtime_id


def test_mcp_runtime_targets_use_one_generation_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    client = ApplicationRuntimeClient(app_name="shop", workspace=workspace)
    ready = {
        "status": "ready",
        "app_name": "shop",
        "runtime_id": _RUNTIME_A,
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "pid": 1234,
        "request_timeout_seconds": 90.0,
        "mcp": {
            "runtime_servers": ["default"],
            "installed_auth": {"default": "application-context"},
        },
    }
    service_info = SimpleNamespace(
        base_url="http://127.0.0.1:4321",
        token="runtime-secret-a",
        pid=1234,
        runtime_id=_RUNTIME_A,
        runtime_fingerprint=client.runtime_fingerprint,
        artifact_identity=client.artifact_identity,
    )
    ensure_calls: list[bool] = []
    service_info_calls: list[bool] = []
    monkeypatch.setattr(
        client,
        "ensure_running",
        lambda: (ensure_calls.append(True), ready)[1],
    )
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda: (service_info_calls.append(True), service_info)[1],
    )
    context = ApplicationInvocationContext(
        headers={"Authorization": "Bearer application-secret"},
        request_id="request-a",
        provenance="installed-mcp",
    )

    target = client.mcp_runtime_targets(invocation_context=context)["default"]

    assert ensure_calls == [True]
    assert service_info_calls == [True]
    assert target.runtime_id == _RUNTIME_A
    assert target.request_timeout_seconds == 90.0
    assert target.url == "http://127.0.0.1:4321/_stackemic/runtime/mcp/default"
    assert dict(target.headers) == {
        "authorization": "Bearer application-secret",
        "x-request-id": "request-a",
        "x-stackemic-default-workspace-path": str(workspace.resolve()),
        "x-stackemic-runtime-token": "runtime-secret-a",
        "x-stackemic-artifact-identity": client.artifact_identity,
    }
    secrets = credential_values_from_headers(target.headers)
    assert str(workspace.resolve()) not in secrets
    assert {"application-secret", "runtime-secret-a", client.artifact_identity} <= set(secrets)
    assert redact_credentials(
        f"outside the roots ({workspace.resolve()}) token=runtime-secret-a",
        secrets,
    ) == (f"outside the roots ({workspace.resolve()}) token=[REDACTED]")


@pytest.mark.parametrize(
    "request_timeout_seconds",
    [None, True, 0, -1, float("inf"), "30"],
)
def test_mcp_runtime_targets_reject_invalid_request_timeout_metadata(
    request_timeout_seconds: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    ready = {
        "mcp": {
            "runtime_servers": ["default"],
            "installed_auth": {"default": "public"},
        },
        "request_timeout_seconds": request_timeout_seconds,
    }
    service_info = SimpleNamespace(
        base_url="http://127.0.0.1:4321",
        token="runtime-secret",
        runtime_id=_RUNTIME_A,
    )
    monkeypatch.setattr(client, "_mcp_runtime_snapshot", lambda: (ready, service_info))

    with pytest.raises(ApplicationRuntimeError, match="request timeout metadata"):
        client.mcp_runtime_targets()


@pytest.mark.parametrize(
    ("runtime_id", "pid", "runtime_fingerprint"),
    [
        (_RUNTIME_B, 1234, "client"),
        (_RUNTIME_A, 5678, "client"),
        (_RUNTIME_A, 1234, "other"),
    ],
)
def test_mcp_runtime_targets_reject_mixed_generation_snapshots(
    runtime_id: str,
    pid: int,
    runtime_fingerprint: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    ready = {
        "status": "ready",
        "app_name": "shop",
        "runtime_id": _RUNTIME_A,
        "runtime_fingerprint": "client",
        "artifact_identity": client.artifact_identity,
        "pid": 1234,
        "mcp": {
            "runtime_servers": ["default"],
            "installed_auth": {"default": "public"},
        },
    }
    ensure_calls: list[bool] = []
    service_info_calls: list[bool] = []
    monkeypatch.setattr(
        client,
        "ensure_running",
        lambda: (ensure_calls.append(True), ready)[1],
    )
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda: (
            service_info_calls.append(True),
            SimpleNamespace(
                base_url="http://127.0.0.1:4321",
                token="runtime-secret",
                pid=pid,
                runtime_id=runtime_id,
                runtime_fingerprint=runtime_fingerprint,
                artifact_identity=client.artifact_identity,
            ),
        )[1],
    )

    with pytest.raises(ApplicationRuntimeConflict, match="generation changed"):
        client.mcp_runtime_targets()
    assert len(ensure_calls) == 3
    assert len(service_info_calls) == 3


def test_mcp_runtime_targets_retry_a_generation_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")

    def ready(runtime_id: str, pid: int) -> dict[str, object]:
        return {
            "status": "ready",
            "app_name": "shop",
            "runtime_id": runtime_id,
            "runtime_fingerprint": client.runtime_fingerprint,
            "artifact_identity": client.artifact_identity,
            "pid": pid,
            "request_timeout_seconds": 30.0,
            "mcp": {
                "runtime_servers": ["default"],
                "installed_auth": {"default": "public"},
            },
        }

    readiness = iter((ready(_RUNTIME_A, 1234), ready(_RUNTIME_B, 5678)))
    service_info = iter(
        (
            SimpleNamespace(
                base_url="http://127.0.0.1:4321",
                token="runtime-secret-b",
                pid=5678,
                runtime_id=_RUNTIME_B,
                runtime_fingerprint=client.runtime_fingerprint,
                artifact_identity=client.artifact_identity,
            ),
            SimpleNamespace(
                base_url="http://127.0.0.1:4321",
                token="runtime-secret-b",
                pid=5678,
                runtime_id=_RUNTIME_B,
                runtime_fingerprint=client.runtime_fingerprint,
                artifact_identity=client.artifact_identity,
            ),
        )
    )
    monkeypatch.setattr(client, "ensure_running", lambda: next(readiness))
    monkeypatch.setattr(client, "_service_info", lambda: next(service_info))

    target = client.mcp_runtime_targets()["default"]

    assert target.runtime_id == _RUNTIME_B
    assert dict(target.headers)["x-stackemic-runtime-token"] == "runtime-secret-b"


@pytest.mark.asyncio
async def test_runtime_without_stdio_exposes_no_private_mcp_bridge(
    tmp_path: Path,
) -> None:
    runtime = _runtime([])
    runtime.stackemic.outputs["fastmcp"] = SimpleNamespace(
        runtime_mounts=(),
        metadata={
            "servers": {
                "default": {
                    "transports": {
                        "streamable-http": {"path": "/mcp/default"},
                    }
                }
            }
        },
    )
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        ready = await client.get(
            "/_stackemic/runtime/ready",
            headers={"Authorization": "Bearer secret"},
        )
        private_bridge = await client.post(
            "/_stackemic/runtime/mcp/default",
            headers={"Authorization": "Bearer secret"},
        )

    assert ready.json()["mcp"] == {
        "runtime_servers": [],
        "installed_auth": {},
        "public_endpoints": {
            "default": {
                "streamable-http": "http://127.0.0.1:1234/mcp/default",
            }
        },
    }
    assert private_bridge.status_code == 404


def test_a_port_in_use_reaches_the_launcher_as_its_own_error(monkeypatch) -> None:
    """The runtime binds the socket, so the launcher sees only what the answer says."""

    runtime = _runtime([])

    async def acquire(host: str, port: int) -> dict[str, object]:
        server = await asyncio.get_running_loop().create_server(asyncio.Protocol, host, port)
        server.close()
        return {}

    runtime.acquire_asgi_listener = acquire

    async def answer(port: int) -> httpx.Response:
        transport = httpx.ASGITransport(app=runtime)
        async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
            return await client.post(
                "/_stackemic/runtime/asgi/listeners",
                headers={"Authorization": "Bearer secret"},
                json={"host": "127.0.0.1", "port": port},
            )

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        response = asyncio.run(answer(port))
    assert response.status_code == 409
    assert response.json() == {
        "error": f"The address 127.0.0.1:{port} is already in use.",
        "code": "address_in_use",
    }

    class _Opener:
        def open(self, request: Any, *, timeout: float) -> None:
            raise HTTPError(request.full_url, 409, "Conflict", Message(), BytesIO(response.content))

    client = ApplicationRuntimeClient(app_name="demo")
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda **_: SimpleNamespace(
            base_url="http://127.0.0.1:1", token="secret", artifact_identity="a"
        ),
    )
    monkeypatch.setattr(runtime_client, "build_opener", lambda *_: _Opener())
    with pytest.raises(ApplicationRuntimeAddressInUse, match="already in use"):
        client.acquire_asgi_listener("127.0.0.1", port, timeout_seconds=1)


@pytest.mark.asyncio
async def test_runtime_registers_public_listener_through_authenticated_control_plane() -> None:
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        created = await client.post(
            "/_stackemic/runtime/asgi/listeners",
            headers={"Authorization": "Bearer secret"},
            json={"host": "127.0.0.1", "port": 8123},
        )
        heartbeat = await client.post(
            "/_stackemic/runtime/asgi/listeners/heartbeat",
            headers={"Authorization": "Bearer secret"},
            json={"lease_id": created.json()["lease_id"]},
        )
        listed = await client.get(
            "/_stackemic/runtime/asgi/listeners",
            headers={"Authorization": "Bearer secret"},
        )
        released = await client.request(
            "DELETE",
            "/_stackemic/runtime/asgi/listeners",
            headers={"Authorization": "Bearer secret"},
            json={"lease_id": created.json()["lease_id"]},
        )
        after_release = await client.get(
            "/_stackemic/runtime/asgi/listeners",
            headers={"Authorization": "Bearer secret"},
        )

    assert created.status_code == 200
    assert created.json() == {
        "host": "127.0.0.1",
        "port": 8123,
        "url": "http://127.0.0.1:8123",
        "lease_id": "lease-1",
        "lease_timeout_seconds": 10,
    }
    assert heartbeat.json() == created.json()
    assert listed.json() == [
        {
            "host": "127.0.0.1",
            "port": 8123,
            "url": "http://127.0.0.1:8123",
        }
    ]
    assert released.json() == {"released": True}
    assert after_release.json() == []


@pytest.mark.asyncio
async def test_runtime_stack_dump_names_task_and_thread_locations_behind_the_token() -> None:
    runtime = _runtime([])
    released = asyncio.Event()

    async def parked_on_event() -> None:
        await released.wait()

    parked = asyncio.create_task(parked_on_event(), name="parked-on-event")
    await asyncio.sleep(0)
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        rejected = await client.get("/_stackemic/runtime/stack")
        dumped = await client.get(
            "/_stackemic/runtime/stack",
            headers={"Authorization": "Bearer secret"},
        )
    released.set()
    await parked

    assert rejected.status_code == 401
    assert dumped.status_code == 200
    payload = dumped.json()
    assert payload["pid"] == os.getpid()
    task = next(item for item in payload["tasks"] if item["name"] == "parked-on-event")
    assert "parked_on_event" in task["stack"][0]
    assert any("Event.wait" in frame for frame in task["stack"])
    assert task["awaiting"] in {"Future", "FutureIter"}
    main_thread = next(item for item in payload["threads"] if item["name"] == "MainThread")
    assert main_thread["stack"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "signal", "shutdown", ""])
async def test_runtime_shutdown_requires_a_control_reason(reason: str | None) -> None:
    shutdowns: list[str] = []
    runtime = _runtime(shutdowns)
    payload: dict[str, object] = {
        "runtime_id": runtime.runtime_id,
        "runtime_fingerprint": runtime.runtime_fingerprint,
    }
    if reason is not None:
        payload["reason"] = reason
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/shutdown",
            headers={"Authorization": "Bearer secret"},
            json=payload,
        )

    assert response.status_code == 400
    assert response.json() == {"error": "invalid shutdown reason"}
    assert shutdowns == []


@pytest.mark.asyncio
async def test_runtime_shutdown_forwards_the_upgrade_handoff_reason() -> None:
    shutdowns: list[str] = []
    runtime = _runtime(shutdowns)
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/shutdown",
            headers={"Authorization": "Bearer secret"},
            json={
                "runtime_id": runtime.runtime_id,
                "runtime_fingerprint": runtime.runtime_fingerprint,
                "reason": "upgrade_handoff",
            },
        )

    assert response.status_code == 200
    assert shutdowns == ["upgrade_handoff"]


@pytest.mark.asyncio
async def test_runtime_shutdown_is_conditional_on_observed_generation() -> None:
    shutdowns: list[str] = []
    runtime = _runtime(shutdowns)
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        stale = await client.post(
            "/_stackemic/runtime/shutdown",
            headers={"Authorization": "Bearer secret"},
            json={
                "runtime_id": "replaced-runtime",
                "runtime_fingerprint": runtime.runtime_fingerprint,
                "reason": "runtime_stop",
            },
        )
        current = await client.post(
            "/_stackemic/runtime/shutdown",
            headers={"Authorization": "Bearer secret"},
            json={
                "runtime_id": runtime.runtime_id,
                "runtime_fingerprint": runtime.runtime_fingerprint,
                "reason": "runtime_stop",
            },
        )

    assert stale.status_code == 409
    assert stale.json() == {"error": "runtime generation changed"}
    assert shutdowns == ["runtime_stop"]
    assert current.status_code == 200


@pytest.mark.asyncio
async def test_runtime_rejects_invalid_cli_payload(tmp_path: Path) -> None:
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={"argv": "not-a-list"},
        )
    assert response.status_code == 400
    assert response.json() == {"error": "argv must be a list of strings"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (
            {"argv": [], "environment": {}, "queue_timeout_seconds": 30},
            "workspace must be an absolute directory path",
        ),
        (
            {"argv": [], "workspace": "relative", "environment": {}, "queue_timeout_seconds": 30},
            "workspace must be an absolute directory path",
        ),
        (
            {
                "argv": [],
                "workspace": "/path/that/does/not/exist",
                "environment": {},
                "queue_timeout_seconds": 30,
            },
            "workspace must be an absolute directory path",
        ),
    ],
)
async def test_runtime_rejects_invalid_cli_workspace(
    payload: dict[str, object],
    error: str,
) -> None:
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json=payload,
        )
    assert response.status_code == 400
    assert response.json() == {"error": error}


@pytest.mark.asyncio
@pytest.mark.parametrize("queue_timeout", [None, 0, -1, "30", True])
async def test_runtime_requires_a_positive_cli_queue_timeout(
    tmp_path: Path,
    queue_timeout: object,
) -> None:
    payload: dict[str, object] = {"argv": ["status"], "workspace": str(tmp_path)}
    if queue_timeout is not None:
        payload["queue_timeout_seconds"] = queue_timeout
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json=payload,
        )

    assert response.status_code == 400
    assert response.json() == {
        "error": "queue_timeout_seconds must be a positive number of seconds"
    }
    assert runtime.readiness()["cli_invocations"]["active"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environment", "error"),
    [
        ({}, "environment must be a JSON object of strings"),
        ({"environment": []}, "environment must be a JSON object of strings"),
        ({"environment": {"A": 1}}, "environment must be a JSON object of strings"),
        (
            {"environment": {"STACKEMIC_X": "1"}},
            "environment must not contain the runtime variable 'STACKEMIC_X'",
        ),
    ],
)
async def test_runtime_rejects_invalid_cli_environment(
    tmp_path: Path,
    environment: dict[str, object],
    error: str,
) -> None:
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["status"],
                "workspace": str(tmp_path),
                "queue_timeout_seconds": 30,
                **environment,
            },
        )

    assert response.status_code == 400
    assert response.json() == {"error": error}


@pytest.mark.asyncio
async def test_runtime_passes_the_caller_environment_to_the_cli_runner(tmp_path: Path) -> None:
    class _RecordingRunner:
        def __init__(self) -> None:
            self.requests: list[CliRequest] = []

        async def run(self, request: CliRequest) -> dict[str, object]:
            self.requests.append(request)
            return {"exit_code": 0, "stdout": "", "stderr": ""}

        def snapshot(self) -> dict[str, int]:
            return {}

        def shutdown(self) -> None:
            return None

    runner = _RecordingRunner()
    runtime = _runtime([], cli_runner=runner)
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["status"],
                "workspace": str(tmp_path),
                "environment": {"CALLER_PROBE": "probe-value-7f3a"},
                "queue_timeout_seconds": 30,
            },
        )

    assert response.status_code == 200
    assert runner.requests[0].environment == {"CALLER_PROBE": "probe-value-7f3a"}
    assert "probe-value-7f3a" not in repr(runner.requests[0])


@pytest.mark.asyncio
async def test_runtime_rejects_file_as_cli_workspace(tmp_path: Path) -> None:
    workspace_file = tmp_path / "not-a-directory"
    workspace_file.write_text("file", encoding="utf-8")
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": [],
                "workspace": str(workspace_file),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        )

    assert response.status_code == 400
    assert response.json() == {"error": "workspace must be an absolute directory path"}


@pytest.mark.asyncio
async def test_runtime_canonicalizes_cli_workspace_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    symlink = tmp_path / "workspace-link"
    symlink.symlink_to(target, target_is_directory=True)
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["status"],
                "workspace": str(symlink),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        )

    assert response.status_code == 200
    assert f"workspace={target.resolve()}" in response.json()["stdout"]


@pytest.mark.asyncio
async def test_concurrent_cli_workspaces_do_not_bleed(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    runtime = _runtime([])
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        responses = await asyncio.gather(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(first),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            ),
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["second"],
                    "workspace": str(second),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            ),
        )

    assert f"workspace={first.resolve()}" in responses[0].json()["stdout"]
    assert f"workspace={second.resolve()}" in responses[1].json()["stdout"]


async def _wait_for_cli_invocations(
    runtime: ApplicationRuntimeASGI,
    **expected: int,
) -> dict[str, object]:
    deadline = asyncio.get_running_loop().time() + 2
    while asyncio.get_running_loop().time() < deadline:
        snapshot = cast(dict[str, object], runtime.readiness().get("cli_invocations", {}))
        if all(snapshot.get(name) == value for name, value in expected.items()):
            return snapshot
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"CLI invocation state did not reach {expected}: "
        f"{runtime.readiness().get('cli_invocations')}"
    )


@pytest.mark.asyncio
async def test_blocked_cli_does_not_serialize_another_workspace(tmp_path: Path) -> None:
    blocked_workspace = tmp_path / "blocked"
    fast_workspace = tmp_path / "fast"
    blocked_workspace.mkdir()
    fast_workspace.mkdir()
    blocked_entered = threading.Event()
    release_blocked = threading.Event()
    fast_finished = threading.Event()

    class _ConcurrentCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del invocation_context
            if argv == ["blocked"]:
                blocked_entered.set()
                assert release_blocked.wait(timeout=5)
            else:
                fast_finished.set()
            print(f"{argv[0]} workspace={workspace}")
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _ConcurrentCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        blocked_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["blocked"],
                    "workspace": str(blocked_workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(blocked_entered.wait, 2)
        fast_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["fast"],
                    "workspace": str(fast_workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        fast_finished_while_blocked = await asyncio.to_thread(fast_finished.wait, 2)
        release_blocked.set()
        blocked_response, fast_response = await asyncio.gather(blocked_task, fast_task)

    assert fast_finished_while_blocked
    assert blocked_response.json()["exit_code"] == 0
    assert fast_response.json()["exit_code"] == 0


@pytest.mark.asyncio
async def test_cached_cli_result_remains_available_under_other_workspace_load(
    tmp_path: Path,
) -> None:
    blocked_workspace = tmp_path / "blocked"
    cached_workspace = tmp_path / "cached"
    blocked_workspace.mkdir()
    cached_workspace.mkdir()
    blocked_entered = threading.Event()
    release_blocked = threading.Event()
    cache_returned = threading.Event()

    class _CachedCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del invocation_context
            if argv == ["blocked"]:
                blocked_entered.set()
                assert release_blocked.wait(timeout=5)
                return 0
            print("cached-result")
            cache_returned.set()
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _CachedCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        blocked_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["blocked"],
                    "workspace": str(blocked_workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(blocked_entered.wait, 2)
        cached_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["cached"],
                    "workspace": str(cached_workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        cache_returned_while_blocked = await asyncio.to_thread(cache_returned.wait, 2)
        release_blocked.set()
        _blocked_response, cached_response = await asyncio.gather(blocked_task, cached_task)

    assert cache_returned_while_blocked
    assert cached_response.json() == {
        "exit_code": 0,
        "stderr": "",
        "stdout": "cached-result\n",
    }


@pytest.mark.asyncio
async def test_concurrent_cli_output_is_request_local(tmp_path: Path) -> None:
    workspaces = (tmp_path / "first", tmp_path / "second")
    for workspace in workspaces:
        workspace.mkdir()
    entered = {name: threading.Event() for name in ("first", "second")}

    class _OutputCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            name = argv[0]
            other = "second" if name == "first" else "first"
            print(f"{name}-stdout-before")
            print(f"{name}-stderr-before", file=sys.stderr)
            entered[name].set()
            assert entered[other].wait(timeout=2)
            print(f"{name}-stdout-after")
            print(f"{name}-stderr-after", file=sys.stderr)
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _OutputCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        responses = await asyncio.gather(
            *(
                client.post(
                    "/_stackemic/runtime/cli",
                    headers={"Authorization": "Bearer secret"},
                    json={
                        "argv": [name],
                        "workspace": str(workspace),
                        "environment": {},
                        "queue_timeout_seconds": 30,
                    },
                )
                for name, workspace in zip(("first", "second"), workspaces, strict=True)
            )
        )

    for name, other, response in zip(
        ("first", "second"),
        ("second", "first"),
        responses,
        strict=True,
    ):
        result = response.json()
        assert result["exit_code"] == 0
        assert result["stdout"] == f"{name}-stdout-before\n{name}-stdout-after\n"
        assert result["stderr"] == f"{name}-stderr-before\n{name}-stderr-after\n"
        assert other not in result["stdout"]
        assert other not in result["stderr"]


@pytest.mark.asyncio
async def test_concurrent_cli_failure_is_isolated_by_workspace(tmp_path: Path) -> None:
    workspaces = (tmp_path / "failing", tmp_path / "successful")
    for workspace in workspaces:
        workspace.mkdir()
    entered = {name: threading.Event() for name in ("failing", "successful")}

    class _FailureCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            name = argv[0]
            other = "successful" if name == "failing" else "failing"
            entered[name].set()
            assert entered[other].wait(timeout=2)
            if name == "failing":
                raise RuntimeError("workspace failure")
            print("successful-result")
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _FailureCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        failing_response, successful_response = await asyncio.gather(
            *(
                client.post(
                    "/_stackemic/runtime/cli",
                    headers={"Authorization": "Bearer secret"},
                    json={
                        "argv": [name],
                        "workspace": str(workspace),
                        "environment": {},
                        "queue_timeout_seconds": 30,
                    },
                )
                for name, workspace in zip(("failing", "successful"), workspaces, strict=True)
            )
        )

    assert failing_response.json() == {
        "exit_code": 1,
        "stderr": "Error: workspace failure\n",
        "stdout": "",
    }
    assert successful_response.json() == {
        "exit_code": 0,
        "stderr": "",
        "stdout": "successful-result\n",
    }


@pytest.mark.asyncio
async def test_same_workspace_cli_invocations_are_serialized(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()

    class _SerializedCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            if argv == ["first"]:
                first_entered.set()
                assert release_first.wait(timeout=5)
            else:
                second_entered.set()
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _SerializedCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        first_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(first_entered.wait, 2)
        second_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["second"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        snapshot = await _wait_for_cli_invocations(runtime, running=1, queued=1)
        second_started_while_first_blocked = second_entered.is_set()
        release_first.set()
        responses = await asyncio.gather(first_task, second_task)

    assert snapshot == {
        "active": 2,
        "capacity": {
            "global_active": 64,
            "global_running": 8,
            "workspace_queued": 8,
        },
        "canceled_before_start_total": 0,
        "canceled_while_running_total": 0,
        "canceling": 0,
        "clients": 2,
        "oldest_canceling_age_seconds": 0.0,
        "oldest_queued_age_seconds": pytest.approx(0.0, abs=2.0),
        "overload_total": 0,
        "queue_timeout_total": 0,
        "queued": 1,
        "running": 1,
        "workspaces": 1,
    }
    assert not second_started_while_first_blocked
    assert [response.json()["exit_code"] for response in responses] == [0, 0]


@pytest.mark.asyncio
async def test_cancelled_cli_request_holds_workspace_until_execution_stops(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    other_workspace = tmp_path / "other"
    workspace.mkdir()
    other_workspace.mkdir()
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()
    other_finished = threading.Event()

    class _CancellationCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            if argv == ["first"]:
                first_entered.set()
                assert release_first.wait(timeout=5)
            elif argv == ["second"]:
                second_entered.set()
            else:
                other_finished.set()
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _CancellationCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        cancelled_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(first_entered.wait, 2)
        cancelled_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled_task
        await _wait_for_cli_invocations(runtime, canceling=1, running=1)

        second_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["second"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        await _wait_for_cli_invocations(runtime, canceling=1, running=1, queued=1)
        second_started_while_cancelled_command_runs = second_entered.is_set()
        other_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["other"],
                    "workspace": str(other_workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        other_finished_while_blocked = await asyncio.to_thread(other_finished.wait, 2)
        release_first.set()
        second_response, other_response = await asyncio.gather(second_task, other_task)
        final_snapshot = await _wait_for_cli_invocations(
            runtime,
            active=0,
            canceling=0,
            queued=0,
            running=0,
            workspaces=0,
        )

    assert not second_started_while_cancelled_command_runs
    assert other_finished_while_blocked
    assert second_response.json()["exit_code"] == 0
    assert other_response.json()["exit_code"] == 0
    assert final_snapshot["active"] == 0


@pytest.mark.asyncio
async def test_cli_overload_returns_structured_retryable_response(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = threading.Event()
    release_first = threading.Event()

    class _BlockedCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            if argv == ["first"]:
                first_started.set()
                assert release_first.wait(timeout=5)
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _BlockedCLI()
    runtime._cli_scheduler = WorkspaceCliScheduler(max_queued_per_workspace=1)
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        first = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(first_started.wait, 2)
        queued = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["queued"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        await _wait_for_cli_invocations(runtime, queued=1)
        overloaded = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["excess"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        )
        release_first.set()
        await asyncio.gather(first, queued)

    assert overloaded.status_code == 429
    assert overloaded.headers["retry-after"] == "1"
    assert overloaded.json() == {
        "code": "application_runtime_cli_overloaded",
        "error": "Application runtime CLI scheduler is at capacity.",
        "queue_depth": 1,
        "retryable": True,
    }


@pytest.mark.asyncio
async def test_real_asgi_disconnect_removes_queued_cli_invocation(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = threading.Event()
    release_first = threading.Event()
    abandoned_started = threading.Event()

    class _DisconnectCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            if argv == ["first"]:
                first_started.set()
                assert release_first.wait(timeout=5)
            elif argv == ["abandoned"]:
                abandoned_started.set()
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _DisconnectCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        first = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(first_started.wait, 2)
        body = json.dumps(
            {
                "argv": ["abandoned"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 30,
            }
        ).encode()
        messages = asyncio.Queue()
        messages.put_nowait({"type": "http.request", "body": body, "more_body": False})
        messages.put_nowait({"type": "http.disconnect"})
        sent: list[dict[str, object]] = []

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        await runtime(
            {
                "type": "http",
                "method": "POST",
                "path": "/_stackemic/runtime/cli",
                "headers": [
                    (b"authorization", b"Bearer secret"),
                    (b"x-stackemic-artifact-identity", b"fixture-fingerprint"),
                ],
            },
            messages.get,
            send,
        )
        await _wait_for_cli_invocations(runtime, canceled_before_start_total=1, queued=0)
        release_first.set()
        await first
        live = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["live"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        )

    assert sent[0]["type"] == "http.response.start"
    assert live.status_code == 200
    assert not abandoned_started.is_set()


@pytest.mark.asyncio
async def test_cli_response_start_disconnect_removes_queued_invocation(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = threading.Event()
    release_first = threading.Event()
    abandoned_started = threading.Event()

    class _DisconnectCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            if argv == ["first"]:
                first_started.set()
                assert release_first.wait(timeout=5)
            elif argv == ["abandoned"]:
                abandoned_started.set()
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _DisconnectCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        first = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(first_started.wait, 2)
        body = json.dumps(
            {
                "argv": ["abandoned"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 30,
            }
        ).encode()
        received_body = False

        async def receive() -> dict[str, object]:
            nonlocal received_body
            if not received_body:
                received_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def disconnected_send(_message: dict[str, object]) -> None:
            raise BrokenPipeError("client disconnected")

        await runtime(
            {
                "type": "http",
                "method": "POST",
                "path": "/_stackemic/runtime/cli",
                "headers": [
                    (b"authorization", b"Bearer secret"),
                    (b"x-stackemic-artifact-identity", b"fixture-fingerprint"),
                ],
            },
            receive,
            disconnected_send,
        )
        await _wait_for_cli_invocations(runtime, canceled_before_start_total=1, queued=0)
        release_first.set()
        await first

    assert not abandoned_started.is_set()


@pytest.mark.asyncio
async def test_cli_invocation_header_supports_authenticated_progress_polling(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = threading.Event()
    release = threading.Event()

    class _ProgressCLI:
        def command_category(self, argv: list[str]) -> str:
            del argv
            return "status"

        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del argv, workspace, invocation_context
            started.set()
            assert release.wait(timeout=5)
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _ProgressCLI()
    body = json.dumps(
        {
            "argv": ["status"],
            "workspace": str(workspace),
            "environment": {},
            "queue_timeout_seconds": 30,
        }
    ).encode()
    receive_blocker = asyncio.Event()
    received_body = False

    async def receive() -> dict[str, object]:
        nonlocal received_body
        if not received_body:
            received_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        await receive_blocker.wait()
        return {"type": "http.disconnect"}

    sent: list[dict[str, object]] = []
    response_started = asyncio.Event()

    async def send(message: dict[str, object]) -> None:
        sent.append(message)
        if message["type"] == "http.response.start":
            response_started.set()

    request = asyncio.create_task(
        runtime(
            {
                "type": "http",
                "method": "POST",
                "path": "/_stackemic/runtime/cli",
                "headers": [
                    (b"authorization", b"Bearer secret"),
                    (b"x-stackemic-artifact-identity", b"fixture-fingerprint"),
                ],
            },
            receive,
            send,
        )
    )
    assert await asyncio.to_thread(started.wait, 2)
    await asyncio.wait_for(response_started.wait(), timeout=2)
    headers = dict(cast(list[tuple[bytes, bytes]], sent[0]["headers"]))
    invocation_id = headers[b"x-stackemic-invocation-id"].decode("ascii")

    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        progress = await client.get(
            f"/_stackemic/runtime/cli/invocations/{invocation_id}",
            headers={"Authorization": "Bearer secret"},
        )
    release.set()
    await request

    assert progress.status_code == 200
    assert progress.json()["state"] == "running"
    assert progress.json()["category"] == "status"
    assert "workspace" not in progress.text


@pytest.mark.asyncio
async def test_cli_coalesces_only_adapter_declared_read_only_requests(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    read_started = threading.Event()
    release_read = threading.Event()
    calls: list[tuple[str, ...]] = []

    class _CoalescingCLI:
        def is_read_only(self, argv: list[str]) -> bool:
            return argv[:1] == ["read"]

        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del workspace, invocation_context
            calls.append(tuple(argv))
            if argv[:1] == ["read"]:
                read_started.set()
                assert release_read.wait(timeout=5)
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _CoalescingCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        first_read = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["read", "records"],
                    "workspace": str(workspace),
                    "coalescing_key": "revision-7",
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(read_started.wait, 2)
        second_read = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["read", "records"],
                    "workspace": str(workspace),
                    "coalescing_key": "revision-7",
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        await asyncio.sleep(0.05)
        assert runtime.readiness()["cli_invocations"]["active"] == 1
        release_read.set()
        read_responses = await asyncio.gather(first_read, second_read)
        mutation_responses = await asyncio.gather(
            *(
                client.post(
                    "/_stackemic/runtime/cli",
                    headers={"Authorization": "Bearer secret"},
                    json={
                        "argv": ["write", "records"],
                        "workspace": str(workspace),
                        "coalescing_key": "revision-7",
                        "environment": {},
                        "queue_timeout_seconds": 30,
                    },
                )
                for _index in range(2)
            )
        )

    assert [response.status_code for response in read_responses] == [200, 200]
    assert [response.status_code for response in mutation_responses] == [200, 200]
    assert calls.count(("read", "records")) == 1
    assert calls.count(("write", "records")) == 2


@pytest.mark.asyncio
async def test_cli_output_capture_does_not_intercept_concurrent_asgi_output(
    tmp_path: Path,
) -> None:
    entered = threading.Event()
    release = threading.Event()

    class _CoordinatedCLI:
        def main(
            self,
            argv: list[str],
            *,
            workspace: Path,
            invocation_context: ApplicationInvocationContext,
        ) -> int:
            del argv, workspace, invocation_context
            print("cli-start")
            entered.set()
            assert release.wait(timeout=2)
            print("cli-end")
            return 0

    class _PrintingTarget:
        async def __call__(self, scope, receive, send) -> None:
            print("asgi-output")
            release.set()
            body = b"ok"
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-length", b"2")],
                }
            )
            await send({"type": "http.response.body", "body": body})

    runtime = _runtime([])
    runtime.stackemic.cli = _CoordinatedCLI()
    runtime.target = _PrintingTarget()
    workspace = tmp_path.resolve()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        command_task = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["status"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(entered.wait, 2)
        application = await client.get("/normal-route")
        command = await command_task

    assert application.text == "ok"
    assert command.json()["stdout"] == "cli-start\ncli-end\n"


@pytest.mark.asyncio
async def test_queued_cli_request_sends_heartbeats_and_reports_its_queue_timeout(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = threading.Event()
    release_first = threading.Event()
    queued_started = threading.Event()

    class _BlockedCLI:
        def main(self, argv, *, workspace, invocation_context) -> int:
            del workspace, invocation_context
            if argv == ["first"]:
                first_started.set()
                assert release_first.wait(timeout=5)
            else:
                queued_started.set()
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _BlockedCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        first = asyncio.create_task(
            client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["first"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
        )
        assert await asyncio.to_thread(first_started.wait, 2)
        request_body = json.dumps(
            {
                "argv": ["queued"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 0.4,
            }
        ).encode()
        delivered = False
        sent: list[dict[str, object]] = []

        async def receive() -> dict[str, object]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": request_body, "more_body": False}
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        await runtime(
            {
                "type": "http",
                "method": "POST",
                "path": "/_stackemic/runtime/cli",
                "headers": [
                    (b"authorization", b"Bearer secret"),
                    (b"x-stackemic-artifact-identity", b"fixture-fingerprint"),
                ],
            },
            receive,
            send,
        )
        release_first.set()
        first_response = await first

    chunks = [message for message in sent if message["type"] == "http.response.body"]
    heartbeats = chunks[:-1]
    assert len(heartbeats) >= 2
    assert all(
        chunk == {"type": "http.response.body", "body": b" ", "more_body": True}
        for chunk in heartbeats
    )
    result = json.loads(b"".join(cast(bytes, chunk["body"]) for chunk in chunks))
    assert result["code"] == "application_runtime_cli_queue_timeout"
    assert result["retryable"] is True
    assert result["queue_timeout_seconds"] == 0.4
    assert result["error"] == (
        "Application runtime CLI invocation did not start within its 0.4 s queue timeout."
    )
    assert result["invocation"]["state"] == "expired"
    assert result["invocation"]["queue_position"] == 1
    assert result["invocation"]["queue_wait_seconds"] >= 0.4
    assert first_response.json()["exit_code"] == 0
    assert not queued_started.is_set()
    assert runtime.readiness()["cli_invocations"]["queue_timeout_total"] == 1


@pytest.mark.asyncio
async def test_running_cli_request_does_not_send_heartbeats(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class _SlowCLI:
        def main(self, argv, *, workspace, invocation_context) -> int:
            del argv, workspace, invocation_context
            time.sleep(0.5)
            return 0

    runtime = _runtime([])
    runtime.stackemic.cli = _SlowCLI()
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["slow"],
                "workspace": str(workspace),
                "environment": {},
                "queue_timeout_seconds": 0.4,
            },
        )

    assert response.content.startswith(b"{")
    assert response.json()["exit_code"] == 0


@pytest.mark.asyncio
async def test_cli_disconnect_stops_the_running_worker_process(tmp_path: Path) -> None:
    import psutil

    from packages.stackemic.tests.unit import cli_worker_apps

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = tmp_path / "blocked.pid"
    runtime = _runtime(
        [],
        cli_runner=CliWorkerPool(
            application=None,
            app_name="worker-app",
            loader=cli_worker_apps.worker_application,
            max_workers=2,
        ),
    )
    transport = httpx.ASGITransport(app=runtime)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
            running = asyncio.create_task(
                client.post(
                    "/_stackemic/runtime/cli",
                    headers={"Authorization": "Bearer secret"},
                    json={
                        "argv": ["block", str(marker)],
                        "workspace": str(workspace),
                        "environment": {},
                        "queue_timeout_seconds": 30,
                    },
                )
            )
            deadline = time.monotonic() + 30
            while not marker.exists() or not marker.read_text(encoding="utf-8"):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.02)
            blocked_pid = int(marker.read_text(encoding="utf-8"))
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            await _wait_for_cli_invocations(
                runtime,
                active=0,
                canceled_while_running_total=1,
            )
            blocked_process_stopped = not psutil.pid_exists(blocked_pid)
            after = await client.post(
                "/_stackemic/runtime/cli",
                headers={"Authorization": "Bearer secret"},
                json={
                    "argv": ["identity"],
                    "workspace": str(workspace),
                    "environment": {},
                    "queue_timeout_seconds": 30,
                },
            )
            workers = runtime.readiness()["cli_workers"]
    finally:
        runtime.shutdown_cli_scheduler()

    assert blocked_process_stopped
    assert after.json()["exit_code"] == 0
    assert f"pid={blocked_pid} " not in after.json()["stdout"]
    assert f"pid={os.getpid()} " not in after.json()["stdout"]
    assert workers == {"processes": 1, "idle": 1, "stopped_total": 1}


def test_runtime_identity_is_installed_app_scoped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    first = runtime_paths.runtime_home("shop")
    same = runtime_paths.runtime_home("shop")
    other_app = runtime_paths.runtime_home("admin")

    assert first == same
    assert first != other_app
    assert first.parent.name == "application-runtimes"
    assert tmp_path.resolve() in first.parents


def test_runtime_identity_ignores_repository_cache_overrides(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "repo-one"))
    first = runtime_paths.runtime_home("shop")
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "repo-two"))
    second = runtime_paths.runtime_home("shop")

    assert first == second


def test_runtime_identity_hash_prevents_sanitized_and_case_collisions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)

    assert runtime_paths.runtime_home("a/b") != runtime_paths.runtime_home("a-b")
    assert runtime_paths.runtime_home("Shop") != runtime_paths.runtime_home("shop")


@pytest.mark.parametrize("app_name", ["", " shop", "shop ", " "])
def test_runtime_identity_rejects_noncanonical_app_names(app_name: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        runtime_paths.runtime_home(app_name)


def test_client_rejects_noncanonical_app_name_before_startup() -> None:
    with pytest.raises(ValueError, match="canonical"):
        ApplicationRuntimeClient(app_name=" shop ")


def test_observer_client_does_not_resolve_local_application_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        runtime_client,
        "application_runtime_identity",
        lambda _name: (_ for _ in ()).throw(AssertionError("identity resolved")),
    )

    client = ApplicationRuntimeClient.for_observation(app_name="cached")

    assert client.app_name == "cached"
    assert client.runtime_identity is None
    assert client.runtime_fingerprint is None
    assert client.artifact_identity is None


def test_observer_reports_authenticated_foreign_generation_as_active(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient.for_observation(app_name="cached")
    monkeypatch.setattr(
        client,
        "_probe_ready",
        lambda **_kwargs: {
            "app_name": "cached",
            "artifact_identity": "workspace-artifact",
            "runtime_fingerprint": "workspace-runtime",
            "runtime_id": _RUNTIME_A,
            "pid": 123,
            "process_started_at": 456.0,
        },
    )

    observation = client.observe(timeout_seconds=1)

    assert observation.status is RuntimeStatus.ACTIVE
    assert observation.runtime_id == _RUNTIME_A


def test_observation_evidence_has_complete_endpoint_fields() -> None:
    observation = RuntimeObservation(
        RuntimeStatus.ACTIVE_UNREACHABLE,
        runtime_id=_RUNTIME_A,
        pid=123,
        process_started_at=456.0,
        lock_held=True,
        lock_owner_pid=123,
        endpoint_available=False,
        endpoint_state="valid_closed",
        endpoint_error="connection refused",
        last_error="readiness failed",
    )

    assert observation.as_evidence() == {
        "endpoint_available": False,
        "endpoint_error": "connection refused",
        "endpoint_state": "valid_closed",
        "last_probe_error": "readiness failed",
        "lock_held": True,
        "lock_owner_pid": 123,
        "pid": 123,
        "process_started_at": 456.0,
        "runtime_id": _RUNTIME_A,
    }


def test_startup_error_copies_json_safe_evidence() -> None:
    evidence = {"phase": "observing", "child_pid": None}
    error = ApplicationRuntimeStartupError(
        "application_runtime_startup_timeout",
        "startup failed",
        status="active_unreachable",
        evidence=evidence,
    )
    evidence["phase"] = "mutated"

    assert error.code == "application_runtime_startup_timeout"
    assert error.status == "active_unreachable"
    assert error.evidence == {"phase": "observing", "child_pid": None}


def test_client_prepares_private_runtime_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    ready = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready),
    )

    assert client.ensure_running() == ready
    assert stat.S_IMODE(client.home.stat().st_mode) == 0o700
    assert not runtime_paths.lifecycle_lock_file(client.home).exists()
    assert not runtime_paths.startup_coordination_lock_file(client.home).exists()
    assert not runtime_paths.startup_state_file(client.home).exists()


def test_spawn_service_prepares_private_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    launches: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(
        "stackemic.runtime.application_service.client.subprocess.Popen",
        lambda *args, **kwargs: launches.append((args, kwargs)),
    )

    client._spawn_service(_RUNTIME_A)

    assert len(launches) == 1
    process_args, options = launches[0]
    assert "stackemic.runtime.application_service.detached_service" in process_args[0]
    assert "creationflags" not in options
    assert "start_new_session" not in options
    if sys.platform != "win32":
        assert stat.S_IMODE((client.home / "service.log").stat().st_mode) == 0o600


def test_windows_runtime_starts_with_a_path_that_has_no_system_folders(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("SYSTEMROOT", r"D:\Windows")
    monkeypatch.setattr(detached_service.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    programs: list[str] = []
    monkeypatch.setattr(
        detached_service.subprocess,
        "run",
        lambda args, **_options: programs.append(args[0]) or SimpleNamespace(returncode=0),
    )

    detached_service._spawn_windows("shop", _RUNTIME_A)

    assert programs == [r"D:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"]


def test_detached_service_launcher_orphans_persistent_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    launches: list[tuple[list[str], dict[str, Any]]] = []
    if sys.platform == "win32":
        monkeypatch.setattr(
            detached_service.subprocess,
            "run",
            lambda args, **kwargs: launches.append((args, kwargs)) or SimpleNamespace(returncode=0),
        )
    else:
        monkeypatch.setattr(
            detached_service.subprocess,
            "Popen",
            lambda args, **kwargs: launches.append((args, kwargs)),
        )

    assert detached_service.main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 0

    assert len(launches) == 1
    args, options = launches[0]
    if sys.platform == "win32":
        assert Path(args[0]).is_file()
        assert args[1:5] == [
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
        ]
        assert options["creationflags"] == subprocess.CREATE_NO_WINDOW
        command = options["env"]["STACKEMIC_DETACHED_COMMAND"]
        assert sys.executable in command
        descriptor = next(tmp_path.glob(".detached-runtime-*.json"))
        payload = json.loads(descriptor.read_text(encoding="utf-8"))
        assert payload["argv"] == ["--app", "shop", "--startup-attempt", _RUNTIME_A]
        assert payload["log_path"] == str(tmp_path / "service.log")
    else:
        assert "stackemic.runtime.application_service.service" in args
        assert args[-4:] == ["--app", "shop", "--startup-attempt", _RUNTIME_A]
        assert args[0] == sys.executable
        assert options["start_new_session"] is True
        assert "creationflags" not in options


_DETACHED_RUNTIME_SCRIPT = """
import os, sys, time
time.sleep(float(sys.argv[1]))
if sys.argv[2] == "signal":
    os.write(int(os.environ[sys.argv[3]]), b"1")
    time.sleep(30)
"""


def _run_detacher_with_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    delay: float,
    mode: str,
) -> tuple[float, list[subprocess.Popen[bytes]]]:
    started: list[subprocess.Popen[bytes]] = []
    original_popen = subprocess.Popen

    def popen(_args: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        process = original_popen(
            [
                sys.executable,
                "-c",
                _DETACHED_RUNTIME_SCRIPT,
                str(delay),
                mode,
                detached_service.DETACH_SIGNAL_ENVIRONMENT_KEY,
            ],
            **kwargs,
        )
        started.append(process)
        return process

    monkeypatch.setattr(detached_service.subprocess, "Popen", popen)
    began = time.monotonic()
    assert detached_service.main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 0
    return time.monotonic() - began, started


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX detacher handshake")
def test_detacher_waits_until_runtime_finishes_its_lock_phase(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # The launcher watches the detacher. An early detacher exit while the runtime
    # still imports looks like a clean runtime exit and starts a second runtime.
    monkeypatch.chdir(tmp_path)
    elapsed, started = _run_detacher_with_runtime(monkeypatch, delay=0.5, mode="signal")
    try:
        assert 0.5 <= elapsed < 10
        assert started[0].poll() is None
    finally:
        started[0].kill()
        started[0].wait()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX detacher handshake")
def test_detacher_returns_when_runtime_exits_without_signal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    elapsed, started = _run_detacher_with_runtime(monkeypatch, delay=0.3, mode="exit")

    assert 0.3 <= elapsed < 10
    assert started[0].wait(timeout=5) == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX detacher handshake")
def test_runtime_lock_loser_signals_its_detacher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    use_account_runtime_root(monkeypatch, tmp_path)
    home = runtime_paths.runtime_home("shop")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    read_end, write_end = os.pipe()
    monkeypatch.setenv(detached_service.DETACH_SIGNAL_ENVIRONMENT_KEY, str(write_end))
    winner = ServiceLock(runtime_paths.service_lock_file(home))
    assert winner.acquire()
    try:
        assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 0
    finally:
        winner.release()
    try:
        assert os.read(read_end, 1) == b"1"
        assert os.read(read_end, 1) == b""
    finally:
        os.close(read_end)
    assert detached_service.DETACH_SIGNAL_ENVIRONMENT_KEY not in os.environ


def test_runtime_fingerprint_is_stable_and_app_specific() -> None:
    assert application_runtime_fingerprint("shop") == application_runtime_fingerprint("shop")
    assert application_runtime_fingerprint("shop") != application_runtime_fingerprint("admin")


def test_duplicate_installed_app_names_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry_points = (
        SimpleNamespace(
            name="shop",
            value="first:create_app",
            dist=SimpleNamespace(metadata={"Name": "first"}, version="1.0"),
            load=lambda: object(),
        ),
        SimpleNamespace(
            name="shop",
            value="second:create_app",
            dist=SimpleNamespace(metadata={"Name": "second"}, version="1.0"),
            load=lambda: object(),
        ),
    )
    monkeypatch.setattr(app_registry, "_iter_app_entry_points", lambda: iter(entry_points))

    with pytest.raises(LookupError, match="multiple distributions.*first.*second"):
        app_registry.resolve_app("shop")
    with pytest.raises(LookupError, match="multiple distributions"):
        app_registry.list_apps()
    with pytest.raises(LookupError, match="multiple distributions"):
        application_runtime_fingerprint("shop")


def test_runtime_identity_comparison_only_allows_monotonic_upgrades() -> None:
    current = {
        "api_version": APPLICATION_RUNTIME_API_VERSION,
        "app_name": "shop",
        "stackemic_version": "1.0.0",
        "entry_point": "shop.app:create_app",
        "distribution": "shop",
        "distribution_version": "1.0.0",
    }
    newer = {
        **current,
        "stackemic_version": "1.1.0",
        "distribution_version": "1.1.0",
    }
    mixed = {
        **current,
        "stackemic_version": "1.1.0",
        "distribution_version": "0.9.0",
    }

    assert compare_runtime_identities(newer, current) is RuntimeIdentityRelation.NEWER
    assert compare_runtime_identities(current, newer) is RuntimeIdentityRelation.OLDER
    assert compare_runtime_identities(current, current) is RuntimeIdentityRelation.SAME
    # Within one installation, a change that versions do not order is a changed install.
    assert compare_runtime_identities(mixed, current) is RuntimeIdentityRelation.CHANGED

    current_with_content = {**current, "artifact_identity": "old-content"}
    newer_with_content = {**newer, "artifact_identity": "new-content"}
    changed_same_version = {**current, "artifact_identity": "new-content"}
    assert (
        compare_runtime_identities(newer_with_content, current_with_content)
        is RuntimeIdentityRelation.NEWER
    )
    assert (
        compare_runtime_identities(changed_same_version, current_with_content)
        is RuntimeIdentityRelation.CHANGED
    )


def test_removed_runtime_home_override_cannot_fork_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setenv("STACKEMIC_RUNTIME_HOME", str(tmp_path / "fork-one"))
    first = runtime_paths.runtime_home("shop")
    monkeypatch.setenv("STACKEMIC_RUNTIME_HOME", str(tmp_path / "fork-two"))
    second = runtime_paths.runtime_home("shop")

    assert first == second


def test_service_rejects_removed_runtime_home_and_workspace_arguments() -> None:
    with pytest.raises(SystemExit):
        service_main(
            [
                "--app",
                "shop",
                "--runtime-home",
                "/tmp/runtime",
                "--workspace",
                "/tmp/workspace",
            ]
        )


def test_service_source_has_no_idle_shutdown_or_caller_selected_home() -> None:
    source = Path(
        "packages/stackemic/src/stackemic/runtime/application_service/service.py"
    ).read_text(encoding="utf-8")
    assert "STACKEMIC_RUNTIME_IDLE_SECONDS" not in source
    assert 'add_argument("--runtime-home"' not in source
    assert 'add_argument("--workspace"' not in source


def test_service_lock_is_os_held_and_reusable_after_release(tmp_path: Path) -> None:
    path = tmp_path / "service.lock"
    owner = ServiceLock(path)
    assert owner.acquire() is True
    assert json.loads(path.read_text()) == os.getpid()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    contender = ServiceLock(path)
    assert contender.acquire() is False
    owner.release()
    assert contender.acquire() is True
    contender.release()
    assert path.exists()


def test_service_lock_probe_reports_ownership_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "service.lock"
    owner = ServiceLock(path)
    assert owner.acquire() is True
    owner_payload = path.read_bytes()

    def no_sync(_descriptor: int) -> None:
        raise AssertionError("a lock probe must not write or sync the lock file")

    # A probe that writes and syncs holds the lock for as long as the disk takes,
    # and a starting runtime that waits for the lock then gives up as a false loser.
    monkeypatch.setattr("stackemic.databases.file_lock.os.fsync", no_sync)
    assert ServiceLock(path).is_held() is True
    owner.release()
    assert ServiceLock(path).is_held() is False
    assert path.read_bytes() == owner_payload


def test_runtime_observation_probes_the_service_lock_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    monkeypatch.setattr(client, "_probe_ready", lambda **_kwargs: None)

    def no_sync(_descriptor: int) -> None:
        raise AssertionError("runtime observation must not write or sync the service lock")

    monkeypatch.setattr("stackemic.databases.file_lock.os.fsync", no_sync)

    observation = client.observe(timeout_seconds=1.0)

    assert observation.status is RuntimeStatus.ABSENT
    assert observation.lock_held is False


def test_service_lock_rejects_symbolic_link_target(tmp_path: Path) -> None:
    target = tmp_path / "target.lock"
    target.write_text("do-not-touch", encoding="utf-8")
    path = tmp_path / "service.lock"
    path.symlink_to(target)

    with pytest.raises((OSError, RuntimeError)):
        ServiceLock(path).acquire()

    assert target.read_text(encoding="utf-8") == "do-not-touch"


@pytest.mark.asyncio
async def test_lifespan_failure_capture_preserves_terminal_startup_cause() -> None:
    async def failing_app(scope, receive, send) -> None:
        assert scope["type"] == "lifespan"
        assert (await receive())["type"] == "lifespan.startup"
        await send(
            {
                "type": "lifespan.startup.failed",
                "message": "schema validation failed: missing table",
            }
        )

    captured_messages: list[dict[str, object]] = []
    capture = _LifespanFailureCapture(failing_app)

    await capture(
        {"type": "lifespan"},
        lambda: asyncio.sleep(0, result={"type": "lifespan.startup"}),
        lambda message: asyncio.sleep(0, result=captured_messages.append(message)),
    )

    assert capture.startup_failure_message == "schema validation failed: missing table"
    assert captured_messages == [
        {
            "type": "lifespan.startup.failed",
            "message": "schema validation failed: missing table",
        }
    ]


def test_service_scrubs_inherited_application_context_before_loading_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_home = tmp_path / "runtime"
    observed: dict[str, str] = {}
    for name in APPLICATION_CONTEXT_ENVIRONMENT_KEYS:
        monkeypatch.setenv(name, f"inherited-{name}")

    def reject_after_observing_environment(_app_name: str) -> None:
        observed.update(
            {
                name: os.environ[name]
                for name in APPLICATION_CONTEXT_ENVIRONMENT_KEYS
                if name in os.environ
            }
        )
        raise RuntimeError("stop after environment inspection")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.runtime_home",
        lambda _app_name: runtime_home,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        reject_after_observing_environment,
    )

    assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 1
    assert observed == {}


def test_service_loads_adapter_application_exports_before_runtime_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_home = tmp_path / "runtime"
    stackemic = SimpleNamespace(name="shop", app=object())
    observed: list[tuple[str, object]] = []

    def load_exports(app_name: str, owner: object) -> None:
        observed.append((app_name, owner))
        raise RuntimeError("stop after adapter export loading")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.runtime_home",
        lambda _app_name: runtime_home,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda _app_name: stackemic,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.load_adapter_applications",
        load_exports,
    )

    assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 1
    assert observed == [("shop", stackemic)]


def _application_on(database_url: str, project_root: Path, **attributes: Any) -> Any:
    return SimpleNamespace(
        name="shop",
        app=object(),
        database_url=database_url,
        project_root=project_root,
        **attributes,
    )


def test_service_refuses_a_database_that_another_runtime_owns(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_home = tmp_path / "runtime"
    database = tmp_path / "state.db"
    other_home = tmp_path / "other-runtime"
    reached_lifecycle: list[bool] = []

    class Application:
        name = "shop"
        app = object()
        database_url = "sqlite:///state.db"
        project_root = tmp_path

        @property
        def _lifecycle(self) -> None:
            reached_lifecycle.append(True)
            return None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.runtime_home",
        lambda _app_name: runtime_home,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda _app_name: Application(),
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.load_adapter_applications",
        lambda _app_name, _owner: None,
    )
    owner = DatabaseOwnership(
        database, application="shop", profile="alice", runtime_home=other_home
    )
    owner.acquire()
    try:
        assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 1
    finally:
        owner.release()

    error = json.loads(runtime_paths.startup_error_file(runtime_home).read_text(encoding="utf-8"))
    assert error["code"] == "database_owned_by_other_runtime"
    assert error["type"] == "DatabaseOwnedError"
    assert str(database.resolve()) in error["message"]
    assert "profile 'alice'" in error["message"]
    assert str(other_home) in error["message"]
    assert reached_lifecycle == []


def test_service_owns_its_database_from_the_app_import_until_it_exits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_home = tmp_path / "runtime"
    database = tmp_path / "data" / "state.db"
    observed: list[dict[str, Any] | None] = []
    records: list[dict[str, Any]] = []

    class Application:
        name = "shop"
        app = object()
        database_url = f"sqlite:///{database}"
        project_root = tmp_path

        @property
        def _lifecycle(self) -> None:
            # The startup fails here, after the database lock and before the schema read.
            observed.append(database_owner(database))
            records.append(
                json.loads(runtime_paths.runtime_database_file(runtime_home).read_text("utf-8"))
            )
            return None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.runtime_home",
        lambda _app_name: runtime_home,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda _app_name: Application(),
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.load_adapter_applications",
        lambda _app_name, _owner: None,
    )

    assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 1

    assert observed == [
        {
            "application": "shop",
            "database": str(database.resolve()),
            "pid": os.getpid(),
            "profile": runtime_paths.runtime_profile("shop"),
            "role": "runtime",
            "runtime_home": str(runtime_home),
        }
    ]
    assert records == [{"database": str(database.resolve()), "pid": os.getpid()}]
    assert database_owner(database) is None
    assert not runtime_paths.runtime_database_file(runtime_home).exists()
    assert not database.exists()


def _host_with_a_preserve_child(tmp_path: Path, on_lifecycle: Callable[[], None]) -> Any:
    class Host:
        name = "shop"
        app = object()
        database_url = "sqlite:///host.db"
        project_root = tmp_path
        preserved_applications = (
            SimpleNamespace(
                name="billing", database_url="sqlite:///child.db", project_root=tmp_path
            ),
        )
        apps = {"billing": SimpleNamespace(mount_path="/apps/billing")}

        @property
        def _lifecycle(self) -> None:
            on_lifecycle()
            return None

    return Host()


@pytest.mark.parametrize("child_is_owned", [False, True])
def test_service_owns_the_database_of_each_preserve_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    child_is_owned: bool,
) -> None:
    runtime_home = tmp_path / "runtime"
    databases = [tmp_path / "child.db", tmp_path / "host.db"]
    observed: list[list[str | None]] = []

    def observe() -> None:
        owners = [database_owner(database) for database in databases]
        observed.append([None if owner is None else owner["application"] for owner in owners])

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.runtime_home",
        lambda _app_name: runtime_home,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda _app_name: _host_with_a_preserve_child(tmp_path, observe),
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.load_adapter_applications",
        lambda _app_name, _owner: None,
    )
    other = DatabaseOwnership(
        databases[0], application="billing", profile=None, runtime_home=tmp_path / "other"
    )
    if child_is_owned:
        other.acquire()
    try:
        assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 1
        # A refused startup keeps no lock on the database of the host.
        assert database_owner(databases[1]) is None
    finally:
        other.release()

    error = json.loads(runtime_paths.startup_error_file(runtime_home).read_text(encoding="utf-8"))
    if child_is_owned:
        assert error["code"] == "database_owned_by_other_runtime"
        assert str(databases[0].resolve()) in error["message"]
        assert observed == []
    else:
        assert observed == [["shop", "shop"]]
    assert database_owner(databases[0]) is None


def test_service_without_a_database_file_takes_no_database_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_home = tmp_path / "runtime"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.runtime_home",
        lambda _app_name: runtime_home,
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        lambda _app_name: _application_on("sqlite://", tmp_path),
    )
    monkeypatch.setattr(
        "stackemic.runtime.application_service.app_registry.load_adapter_applications",
        lambda _app_name, _owner: None,
    )
    taken: list[object] = []
    monkeypatch.setattr(
        "stackemic.runtime.application_service.service.own_databases",
        lambda *args, **kwargs: taken.append((args, kwargs)),
    )

    assert service_main(["--app", "shop", "--startup-attempt", _RUNTIME_A]) == 1
    assert taken == []


def test_runtime_control_socket_reuses_stable_per_app_port(tmp_path: Path) -> None:
    first = bind_runtime_endpoint(tmp_path)
    first_port = first.getsockname()[1]
    first.close()

    second = bind_runtime_endpoint(tmp_path)
    try:
        assert second.getsockname()[1] == first_port
        endpoint = json.loads(
            runtime_paths.service_endpoint_file(tmp_path).read_text(encoding="utf-8")
        )
        assert endpoint == {"host": "127.0.0.1", "port": first_port}
        assert stat.S_IMODE(runtime_paths.service_endpoint_file(tmp_path).stat().st_mode) == 0o600
    finally:
        second.close()


@pytest.mark.asyncio
async def test_listener_manager_coalesces_concurrent_bind_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Socket:
        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", 4321)

    class _Server:
        def __init__(self) -> None:
            self.sockets = [_Socket()]
            self.serving = True

        def is_serving(self) -> bool:
            return self.serving

        def close(self) -> None:
            self.serving = False

        async def wait_closed(self) -> None:
            return None

    calls: list[tuple[str, int]] = []

    async def create_server(_factory, *, host, port, ssl, backlog):
        calls.append((host, port))
        await asyncio.sleep(0)
        return _Server()

    monkeypatch.setattr(
        asyncio,
        "get_running_loop",
        lambda: SimpleNamespace(create_server=create_server),
    )
    owner = SimpleNamespace(
        started=True,
        config=SimpleNamespace(
            http_protocol_class=lambda **_kwargs: None,
            ssl=None,
            backlog=2048,
        ),
        server_state=SimpleNamespace(),
        lifespan=SimpleNamespace(state={}),
        servers=[],
    )
    manager = ASGIListenerManager(lease_timeout_seconds=1)
    manager.attach(owner)

    first, second = await asyncio.gather(
        manager.acquire("127.0.0.1", 0),
        manager.acquire("127.0.0.1", 0),
    )

    assert {key: value for key, value in first.items() if key != "lease_id"} == {
        "host": "127.0.0.1",
        "port": 4321,
        "url": "http://127.0.0.1:4321",
        "lease_timeout_seconds": 1,
    }
    assert first["lease_id"] != second["lease_id"]
    assert calls == [("127.0.0.1", 0)]
    assert len(owner.servers) == 1
    assert await manager.heartbeat(str(first["lease_id"])) == first

    assert await manager.release(str(first["lease_id"])) is True
    assert len(manager.snapshot()) == 1
    assert await manager.release(str(second["lease_id"])) is True
    assert manager.snapshot() == []
    assert owner.servers == []
    await manager.close()


@pytest.mark.asyncio
async def test_listener_manager_expires_crashed_launcher_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Socket:
        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", 4321)

    class _Server:
        def __init__(self) -> None:
            self.sockets = [_Socket()]
            self.serving = True

        def is_serving(self) -> bool:
            return self.serving

        def close(self) -> None:
            self.serving = False

        async def wait_closed(self) -> None:
            return None

    async def create_server(_factory, **_kwargs):
        return _Server()

    monkeypatch.setattr(
        asyncio,
        "get_running_loop",
        lambda: SimpleNamespace(create_server=create_server),
    )
    owner = SimpleNamespace(
        started=True,
        config=SimpleNamespace(
            http_protocol_class=lambda **_kwargs: None,
            ssl=None,
            backlog=2048,
        ),
        server_state=SimpleNamespace(),
        lifespan=SimpleNamespace(state={}),
        servers=[],
    )
    manager = ASGIListenerManager(
        lease_timeout_seconds=0.03,
        reap_interval_seconds=0.005,
    )
    manager.attach(owner)

    await manager.acquire("127.0.0.1", 0)
    await asyncio.sleep(0.08)

    assert manager.snapshot() == []
    assert owner.servers == []
    await manager.close()


@pytest.mark.asyncio
async def test_listener_manager_keeps_leases_through_an_event_loop_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Socket:
        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", 4321)

    class _Server:
        def __init__(self) -> None:
            self.sockets = [_Socket()]
            self.serving = True

        def is_serving(self) -> bool:
            return self.serving

        def close(self) -> None:
            self.serving = False

        async def wait_closed(self) -> None:
            return None

    async def create_server(_factory, **_kwargs):
        return _Server()

    monkeypatch.setattr(
        asyncio,
        "get_running_loop",
        lambda: SimpleNamespace(create_server=create_server),
    )
    owner = SimpleNamespace(
        started=True,
        config=SimpleNamespace(
            http_protocol_class=lambda **_kwargs: None,
            ssl=None,
            backlog=2048,
        ),
        server_state=SimpleNamespace(),
        lifespan=SimpleNamespace(state={}),
        servers=[],
    )
    manager = ASGIListenerManager(
        lease_timeout_seconds=0.1,
        reap_interval_seconds=0.01,
    )
    manager.attach(owner)

    lease = await manager.acquire("127.0.0.1", 0)
    await asyncio.sleep(0.03)
    # A synchronous stall blocks the reaper and every queued heartbeat alike.
    time.sleep(0.3)
    await asyncio.sleep(0.03)

    assert await manager.heartbeat(str(lease["lease_id"])) == lease
    assert len(manager.snapshot()) == 1

    await asyncio.sleep(0.3)

    assert manager.snapshot() == []
    assert owner.servers == []
    await manager.close()


@pytest.mark.asyncio
async def test_event_loop_lag_monitor_reports_and_warns_on_a_stall(
    caplog: pytest.LogCaptureFixture,
) -> None:
    monitor = EventLoopLagMonitor(interval_seconds=0.01, warning_threshold_seconds=0.1)
    monitor.start()
    monitor.start()
    await asyncio.sleep(0.05)
    assert monitor.snapshot()["stalls"] == 0

    with caplog.at_level("WARNING", logger="stackemic.runtime.application_service"):
        time.sleep(0.25)
        await asyncio.sleep(0.05)
    snapshot = monitor.snapshot()
    await monitor.close()

    assert snapshot["stalls"] == 1
    assert snapshot["max_lag_seconds"] >= 0.2
    assert snapshot["warning_threshold_seconds"] == 0.1
    assert "event loop stalled" in caplog.text


def test_listener_manager_reads_the_lease_timeout_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS", raising=False)
    assert ASGIListenerManager.from_environment().lease_timeout_seconds == 10.0

    monkeypatch.setenv("STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS", "45")
    assert ASGIListenerManager.from_environment().lease_timeout_seconds == 45.0

    for invalid in ("0", "-1", "nan", "inf", "soon"):
        monkeypatch.setenv("STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS", invalid)
        with pytest.raises(ValueError, match="STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS"):
            ASGIListenerManager.from_environment()


def test_ensure_running_retries_after_shutdown_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(
        app_name="shop",
        startup_timeout_seconds=5,
    )
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "new",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    readiness = iter(
        [
            {
                "status": "stopping",
                "app_name": "shop",
                "runtime_fingerprint": client.runtime_fingerprint,
                "runtime_id": "old",
            },
            None,
            compatible,
        ]
    )
    spawns: list[bool] = []
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: (
            RuntimeObservation(RuntimeStatus.ABSENT)
            if (item := next(readiness)) is None
            else RuntimeObservation(RuntimeStatus.ACTIVE, readiness=item)
        ),
    )
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: spawns.append(True))
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(asyncio, "sleep", lambda *_args, **_kwargs: None)

    assert client.ensure_running() == compatible
    assert spawns


def test_ensure_running_retries_a_stalled_observation_with_bounded_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(
        app_name="shop",
        startup_timeout_seconds=5,
        request_timeout_seconds=30,
    )
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "new",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    observation_timeouts: list[float] = []

    def observe(*, timeout_seconds: float) -> RuntimeObservation:
        observation_timeouts.append(timeout_seconds)
        if len(observation_timeouts) == 1:
            raise ApplicationRuntimeUnreachable(
                "Application runtime operation reached its deadline."
            )
        return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible)

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    _skip_client_sleep(monkeypatch)

    assert client.ensure_running() == compatible
    assert len(observation_timeouts) == 2
    assert all(0 < timeout <= 5.0 for timeout in observation_timeouts)


def test_ensure_running_waits_through_probe_timeouts_while_the_child_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(
        app_name="shop",
        startup_timeout_seconds=120,
        request_timeout_seconds=300,
    )
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "new",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    probe_timeout = ApplicationRuntimeUnreachable(
        "Application runtime request failed: <urlopen error timed out>"
    )
    observations = iter(
        [
            RuntimeObservation(RuntimeStatus.ABSENT),
            probe_timeout,
            probe_timeout,
            probe_timeout,
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible),
        ]
    )

    def observe(*, timeout_seconds: float) -> RuntimeObservation:
        item = next(observations)
        if isinstance(item, Exception):
            raise item
        return item

    spawns: list[str] = []
    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(
        client,
        "_spawn_service",
        lambda attempt: spawns.append(attempt) or SimpleNamespace(pid=123, poll=lambda: None),
    )
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    _skip_client_sleep(monkeypatch)

    assert client.ensure_running() == compatible
    assert len(spawns) == 1
    record = StartupCoordinator("shop").read()
    assert record is not None
    assert record.state is StartupState.READY


def test_ensure_running_fails_fast_on_invalid_runtime_answers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=120)
    observations: list[float] = []

    def observe(*, timeout_seconds: float) -> RuntimeObservation:
        observations.append(timeout_seconds)
        raise ApplicationRuntimeError("Application runtime returned invalid readiness data.")

    monkeypatch.setattr(client, "observe", observe)
    _skip_client_sleep(monkeypatch)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_startup_failed"
    assert len(observations) == 2


def test_runtime_transport_failures_are_typed_as_unreachable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.error import URLError

    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    monkeypatch.setattr(
        client,
        "_service_info",
        lambda **_kwargs: SimpleNamespace(
            base_url="http://127.0.0.1:1",
            token="token",
            artifact_identity="artifact",
        ),
    )

    class _TimedOutOpener:
        def open(self, _request: Any, timeout: float) -> Any:
            raise URLError(socket.timeout("timed out"))

    monkeypatch.setattr(runtime_client, "build_opener", lambda *_handlers: _TimedOutOpener())

    with pytest.raises(ApplicationRuntimeBusy, match="timed out"):
        client.ready()
    with pytest.raises(ApplicationRuntimeUnreachable, match="reached its deadline"):
        client._remaining(time.monotonic() - 1.0)


def test_listener_lease_calls_end_within_their_timeout_when_the_runtime_never_answers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", request_timeout_seconds=300)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as silent:
        # The kernel accepts the connection; nothing ever reads or answers.
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        port = silent.getsockname()[1]
        monkeypatch.setattr(
            client,
            "_service_info",
            lambda **_kwargs: SimpleNamespace(
                base_url=f"http://127.0.0.1:{port}",
                token="token",
                artifact_identity="artifact",
            ),
        )
        calls = (
            lambda: client.acquire_asgi_listener("127.0.0.1", 8011, timeout_seconds=0.3),
            lambda: client.heartbeat_asgi_listener("lease", timeout_seconds=0.3),
            lambda: client.release_asgi_listener("lease", timeout_seconds=0.3),
        )
        for call in calls:
            started = time.monotonic()
            with pytest.raises(ApplicationRuntimeBusy, match="timed out"):
                call()
            assert time.monotonic() - started < 2.0


def test_ensure_running_reports_service_exit_before_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(
        client,
        "_spawn_service",
        lambda _attempt: SimpleNamespace(pid=123, poll=lambda: -9),
    )
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_child_exit"
    assert raised.value.evidence["child_exit_code"] == -9


def test_ensure_running_reports_spawn_failure_with_structured_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(
        client,
        "_spawn_service",
        lambda _attempt: (_ for _ in ()).throw(OSError("cannot spawn")),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_startup_failed"
    assert raised.value.evidence["spawn_attempted"] is True
    assert raised.value.evidence["last_probe_error"] == "cannot spawn"


def test_ensure_running_bounds_clean_service_lock_loser_respawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    spawns: list[str] = []
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(
        client,
        "_spawn_service",
        lambda attempt: spawns.append(attempt) or SimpleNamespace(pid=123, poll=lambda: 0),
    )
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    _skip_client_sleep(monkeypatch)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_child_exit"
    assert raised.value.evidence["child_exit_code"] == 0
    assert len(spawns) == 2


def test_clean_service_lock_loser_converges_on_compatible_winner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "winner",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    observations = iter(
        [
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible),
        ]
    )
    process = SimpleNamespace(pid=123, poll=lambda: 0)
    monkeypatch.setattr(client, "observe", lambda **_kwargs: next(observations))
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: process)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(monotonic=time.monotonic, sleep=lambda _delay: None),
    )

    assert client.ensure_running() == compatible


def test_clean_service_lock_loser_waits_past_grace_for_compatible_winner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=3)
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "winner",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    observations = iter(
        [
            RuntimeObservation(RuntimeStatus.ABSENT),
            *(
                RuntimeObservation(
                    RuntimeStatus.ACTIVE_UNREACHABLE,
                    lock_held=True,
                    lock_owner_pid=456,
                )
                for _ in range(5)
            ),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible),
        ]
    )
    clock = [0.0]

    process = SimpleNamespace(pid=123, poll=lambda: 0)
    monkeypatch.setattr(client, "observe", lambda **_kwargs: next(observations))
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: process)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda _delay: clock.__setitem__(0, clock[0] + 0.3),
        ),
    )

    assert client.ensure_running() == compatible
    assert clock[0] > runtime_client._ACTIVE_UNREACHABLE_GRACE_SECONDS


def test_clean_service_lock_loser_retries_after_winner_releases_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=5)
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "replacement",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    observations = iter(
        [
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(
                RuntimeStatus.ACTIVE_UNREACHABLE,
                lock_held=True,
                lock_owner_pid=789,
            ),
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible),
        ]
    )
    processes = iter(
        [
            SimpleNamespace(pid=123, poll=lambda: 0),
            SimpleNamespace(pid=456, poll=lambda: None),
        ]
    )
    spawns: list[str] = []
    clock = [0.0]

    monkeypatch.setattr(client, "observe", lambda **_kwargs: next(observations))
    monkeypatch.setattr(
        client,
        "_spawn_service",
        lambda attempt: spawns.append(attempt) or next(processes),
    )
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda _delay: clock.__setitem__(0, clock[0] + 0.6),
        ),
    )

    assert client.ensure_running() == compatible
    assert len(spawns) == 2


def test_ensure_running_spawns_once_while_startup_is_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(
        app_name="shop",
        startup_timeout_seconds=3,
    )
    clock = [0.0]
    spawns: list[bool] = []

    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: spawns.append(True))
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    # Only the client reads this clock: a thread of another test must not move it.
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda _delay: clock.__setitem__(0, clock[0] + 0.6),
        ),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert spawns == [True]
    assert raised.value.code == "application_runtime_startup_timeout"
    assert raised.value.evidence["runtime_status"] == "absent"
    assert raised.value.evidence["spawn_attempted"] is True


def test_ensure_running_terminates_owned_child_after_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    clock = [0.0]

    class Process:
        pid = 123

        def __init__(self) -> None:
            self.terminated = False

        @staticmethod
        def poll() -> None:
            return None

        def terminate(self) -> None:
            self.terminated = True

        @staticmethod
        def wait(*, timeout: float) -> int:
            assert timeout == 1.0
            return 0

    process = Process()
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT),
    )
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: process)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda delay: clock.__setitem__(0, clock[0] + delay),
        ),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert process.terminated is True
    assert raised.value.evidence["child_cleanup"] == "terminated"


def test_owned_child_cleanup_escalates_to_kill() -> None:
    client = ApplicationRuntimeClient(app_name="shop")

    class Process:
        pid = 123

        def __init__(self) -> None:
            self.killed = False
            self.waits = 0

        @staticmethod
        def poll() -> None:
            return None

        @staticmethod
        def terminate() -> None:
            pass

        def wait(self, *, timeout: float) -> int:
            assert timeout == 1.0
            self.waits += 1
            if self.waits == 1:
                raise runtime_client.subprocess.TimeoutExpired("runtime", timeout)
            return 0

        def kill(self) -> None:
            self.killed = True

    process = Process()

    assert client._cleanup_spawned_process(cast(object, process)) == "killed"
    assert process.killed is True


def test_owned_child_cleanup_reports_kill_timeout() -> None:
    client = ApplicationRuntimeClient(app_name="shop")

    class Process:
        pid = 123

        def __init__(self) -> None:
            self.killed = False

        @staticmethod
        def poll() -> None:
            return None

        @staticmethod
        def terminate() -> None:
            pass

        @staticmethod
        def wait(*, timeout: float) -> int:
            raise runtime_client.subprocess.TimeoutExpired("runtime", timeout)

        def kill(self) -> None:
            self.killed = True

    process = Process()

    assert client._cleanup_spawned_process(cast(object, process)) == "kill_timed_out"
    assert process.killed is True


def test_ensure_running_restarts_incompatible_runtime_fingerprint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    # This test checks generation replacement, not filesystem-dependent timing.
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _delay: None),
    )
    client = ApplicationRuntimeClient(
        app_name="shop",
        startup_timeout_seconds=1,
    )
    old = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": "old-fingerprint",
        "runtime_id": "old",
        "runtime_identity": {
            **client.runtime_identity,
            "artifact_identity": "old-artifact",
        },
    }
    new = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "new",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    readiness = iter([old, None, new])
    requests: list[tuple[str, str, dict[str, object] | None, bool]] = []
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: (
            RuntimeObservation(RuntimeStatus.ABSENT)
            if (item := next(readiness)) is None
            else RuntimeObservation(
                (
                    RuntimeStatus.ACTIVE
                    if item.get("runtime_fingerprint") == client.runtime_fingerprint
                    else RuntimeStatus.IDENTITY_MISMATCH
                ),
                readiness=item,
            )
        ),
    )
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: None)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(
        client,
        "_request",
        lambda method, path, payload=None, *, allow_incompatible=False, deadline=None: (
            requests.append((method, path, payload, allow_incompatible))
        ),
    )

    assert client.ensure_running() == new
    assert requests == [
        (
            "POST",
            "/_stackemic/runtime/shutdown",
            {
                "runtime_id": "old",
                "runtime_fingerprint": "old-fingerprint",
                "reason": "upgrade_handoff",
            },
            True,
        )
    ]


def test_ensure_running_retries_transient_shutdown_failure_for_same_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    old = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": "old-fingerprint",
        "runtime_id": "old",
        "runtime_identity": {
            **client.runtime_identity,
            "artifact_identity": "old-artifact",
        },
    }
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "new",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    observations = iter(
        [
            RuntimeObservation(RuntimeStatus.IDENTITY_MISMATCH, readiness=old),
            RuntimeObservation(RuntimeStatus.IDENTITY_MISMATCH, readiness=old),
            RuntimeObservation(RuntimeStatus.ABSENT),
            RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible),
        ]
    )
    shutdowns: list[str] = []
    spawns: list[str] = []
    clock = [0.0]

    def monotonic() -> float:
        return clock[0]

    def sleep(delay: float) -> None:
        clock[0] += delay

    def shutdown(ready: dict[str, object], *, reason: str, deadline: float | None = None) -> bool:
        del deadline
        assert reason == "upgrade_handoff"
        shutdowns.append(str(ready["runtime_id"]))
        if len(shutdowns) == 1:
            raise ApplicationRuntimeError("connection reset")
        return True

    monkeypatch.setattr(client, "observe", lambda **_kwargs: next(observations))
    monkeypatch.setattr(client, "_conditional_shutdown", shutdown)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    monkeypatch.setattr(client, "_spawn_service", lambda attempt: spawns.append(attempt))
    monkeypatch.setattr(runtime_client, "time", SimpleNamespace(monotonic=monotonic, sleep=sleep))

    assert client.ensure_running() == compatible
    assert shutdowns == ["old", "old"]
    assert len(spawns) == 1


def test_ensure_running_waits_for_missing_metadata_during_service_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=4)
    clock = [0.0]
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda delay: clock.__setitem__(0, clock[0] + delay),
        ),
    )
    ready = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
        "runtime_id": "ready-generation",
        "pid": 123,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
    }

    def observe(**_kwargs):
        if clock[0] < 1.5:
            return RuntimeObservation(
                RuntimeStatus.ACTIVE_UNREACHABLE,
                lock_held=True,
                lock_owner_pid=999_999,
                endpoint_state="missing",
                last_error="Unable to read the application runtime service metadata file.",
            )
        return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    assert client.ensure_running() == ready
    assert clock[0] >= 1.5


def test_ensure_running_waits_for_its_spawned_service_to_publish_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=4)
    clock = [0.0]
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda delay: clock.__setitem__(0, clock[0] + delay),
        ),
    )
    ready = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
        "runtime_id": "ready-generation",
        "pid": 456,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
    }
    client.home.mkdir(parents=True, exist_ok=True)
    runtime_paths.service_info_file(client.home).write_text("{}", encoding="utf-8")
    observations = [RuntimeObservation(RuntimeStatus.ABSENT)]

    def observe(**_kwargs):
        if observations:
            return observations.pop()
        if clock[0] < 1.5:
            return RuntimeObservation(
                RuntimeStatus.ACTIVE_UNREACHABLE,
                lock_held=True,
                lock_owner_pid=456,
                endpoint_state="valid_closed",
                last_error="Unable to read the application runtime service metadata file.",
            )
        return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(
        client, "_spawn_service", lambda _attempt: SimpleNamespace(pid=123, poll=lambda: None)
    )
    monkeypatch.setattr(client, "_read_startup_error", lambda _attempt: None)
    assert client.ensure_running() == ready
    assert clock[0] >= 1.5


def test_ensure_running_waits_while_its_new_runtime_removes_a_stale_startup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The detached launcher child exits 0, the new runtime holds the service
    # lock, and it removes the stale startup error record while it is polled.
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=4)
    clock = [0.0]
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda delay: clock.__setitem__(0, clock[0] + delay),
        ),
    )
    ready = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
        "runtime_id": "ready-generation",
        "pid": 456,
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
    }
    client.home.mkdir(parents=True, exist_ok=True)
    client.home.chmod(0o700)
    error_path = runtime_paths.startup_error_file(client.home)
    error_path.write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "app_name": "shop",
                "startup_attempt_id": "00000000-0000-4000-8000-000000000000",
                "code": "application_runtime_startup_failed",
                "message": "previous attempt failed",
                "recorded_at": 1.0,
                "type": "RuntimeError",
            }
        ),
        encoding="utf-8",
    )
    error_path.chmod(0o600)
    observations = [RuntimeObservation(RuntimeStatus.ABSENT)]

    def observe(**_kwargs):
        if observations:
            return observations.pop()
        if clock[0] < 1.5:
            return RuntimeObservation(
                RuntimeStatus.ACTIVE_UNREACHABLE,
                lock_held=True,
                lock_owner_pid=456,
                endpoint_state="valid_closed",
                last_error="Unable to read the application runtime service metadata file.",
            )
        return RuntimeObservation(RuntimeStatus.ACTIVE, readiness=ready)

    real_read = runtime_client.read_private_file

    def read_while_runtime_removes_record(path: Path, **kwargs: Any) -> bytes:
        if path == error_path and error_path.exists():
            error_path.unlink()
        return real_read(path, **kwargs)

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(
        client, "_spawn_service", lambda _attempt: SimpleNamespace(pid=123, poll=lambda: 0)
    )
    monkeypatch.setattr(runtime_client, "read_private_file", read_while_runtime_removes_record)

    assert client.ensure_running() == ready
    assert not error_path.exists()


def test_ensure_running_failure_names_the_error_that_stopped_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=4)
    monkeypatch.setattr(
        runtime_client,
        "time",
        SimpleNamespace(monotonic=time.monotonic, sleep=lambda _delay: None),
    )
    observations = [RuntimeObservation(RuntimeStatus.ABSENT)]

    def observe(**_kwargs):
        if observations:
            return observations.pop()
        return RuntimeObservation(
            RuntimeStatus.ACTIVE_UNREACHABLE,
            lock_held=True,
            lock_owner_pid=456,
            endpoint_state="valid_closed",
            last_error="Unable to read the application runtime service metadata file.",
        )

    startup_error_reads: list[str] = []

    def unavailable_on_second_read(attempt: str) -> None:
        startup_error_reads.append(attempt)
        if len(startup_error_reads) > 1:
            raise ApplicationRuntimeError("Application runtime startup error is unavailable.")

    monkeypatch.setattr(client, "observe", observe)
    monkeypatch.setattr(
        client, "_spawn_service", lambda _attempt: SimpleNamespace(pid=123, poll=lambda: 0)
    )
    monkeypatch.setattr(client, "_read_startup_error", unavailable_on_second_read)

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_startup_failed"
    assert raised.value.evidence["last_probe_error"] == (
        "Unable to read the application runtime service metadata file."
    )
    assert raised.value.evidence["failure_cause"] == (
        "ApplicationRuntimeError: Application runtime startup error is unavailable."
    )
    assert "cause=ApplicationRuntimeError: Application runtime startup error is unavailable." in (
        str(raised.value)
    )


def test_ensure_running_bounds_unknown_active_unreachable_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    # The budget is longer than the unreachable grace period, so the result does not depend
    # on how fast the startup lock and record files answer.
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=3.0)
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(
            RuntimeStatus.ACTIVE_UNREACHABLE,
            lock_held=True,
            lock_owner_pid=999_999,
            endpoint_state="valid_closed",
            last_error="connection refused",
        ),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_active_unreachable"
    assert raised.value.evidence["lock_owner_pid"] == 999_999
    assert raised.value.evidence["last_probe_error"] == "connection refused"


def test_ensure_running_waits_for_a_live_lock_owner_that_is_still_starting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setattr(runtime_client, "_ACTIVE_UNREACHABLE_GRACE_SECONDS", 0.0)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=120)
    compatible = {
        "status": "ready",
        "app_name": "shop",
        "runtime_fingerprint": client.runtime_fingerprint,
        "runtime_id": "new",
        "pid": os.getpid(),
        "process_started_at": 456.0,
        "url": "http://127.0.0.1:1234",
        "artifact_identity": client.artifact_identity,
        "schema_attestation": {"verified": True},
    }
    starting = RuntimeObservation(
        RuntimeStatus.ACTIVE_UNREACHABLE,
        lock_held=True,
        lock_owner_pid=os.getpid(),
        endpoint_state="valid_closed",
        last_error="Unable to read the application runtime service metadata file.",
    )
    observations = iter(
        [starting] * 6 + [RuntimeObservation(RuntimeStatus.ACTIVE, readiness=compatible)]
    )
    runtime_client.service_info_file(client.home).parent.mkdir(parents=True, exist_ok=True)
    runtime_client.service_info_file(client.home).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(client, "observe", lambda **_kwargs: next(observations))
    _skip_client_sleep(monkeypatch)

    assert client.ensure_running() == compatible


def test_replacement_rejects_missing_runtime_identity() -> None:
    client = ApplicationRuntimeClient(app_name="shop")

    with pytest.raises(ApplicationRuntimeError, match="runtime identity"):
        client.assert_replacement_allowed(
            {
                "status": "ready",
                "runtime_id": "old",
                "runtime_fingerprint": "old",
            }
        )


def test_ensure_running_never_downgrades_newer_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    client.runtime_identity = {
        **client.runtime_identity,
        "stackemic_version": "1.0.0",
        "entry_point": "shop:create_app",
        "distribution": "shop",
        "distribution_version": "1.0.0",
    }
    installed = dict(client.runtime_identity)
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)
    newer = {
        "status": "ready",
        "app_name": "shop",
        "runtime_id": "newer",
        "runtime_fingerprint": "newer-fingerprint",
        "runtime_identity": {
            **client.runtime_identity,
            "stackemic_version": "2.0.0",
            "distribution_version": "2.0.0",
        },
    }
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.IDENTITY_MISMATCH, readiness=newer),
    )
    spawns: list[bool] = []
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: spawns.append(True))

    with pytest.raises(ApplicationRuntimeError, match="newer generation"):
        client.ensure_running()
    assert spawns == []


def _content_identities(
    client: ApplicationRuntimeClient,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Return three generations of one app version that differ only in content."""

    base = {
        **client.runtime_identity,
        "stackemic_version": "1.0.0",
        "entry_point": "shop:create_app",
        "distribution": "shop",
        "distribution_version": "1.0.0",
    }
    return tuple(  # type: ignore[return-value]
        {**base, "artifact_identity": digest} for digest in ("digest-one", "digest-two", "digest-3")
    )


def _ready_generation(identity: dict[str, Any], runtime_id: str = "current") -> dict[str, Any]:
    return {
        "status": "ready",
        "app_name": "shop",
        "runtime_id": runtime_id,
        "runtime_fingerprint": runtime_identity_fingerprint(identity),
        "artifact_identity": identity["artifact_identity"],
        "runtime_identity": identity,
    }


def _stale_client_log(client: ApplicationRuntimeClient) -> list[dict[str, Any]]:
    path = runtime_paths.client_log_file(client.home)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("captured_version", ["1.0.0", "1.0.1"])
def test_ensure_running_refuses_stale_client_when_running_generation_is_installed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    captured_version: str,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    captured, installed, _other = _content_identities(client)
    client.runtime_identity = {**captured, "distribution_version": captured_version}
    client.runtime_fingerprint = runtime_identity_fingerprint(client.runtime_identity)
    client.artifact_identity = captured["artifact_identity"]
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)
    ready = _ready_generation(installed)
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(RuntimeStatus.IDENTITY_MISMATCH, readiness=ready),
    )
    actions: list[str] = []
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: actions.append("spawn"))
    monkeypatch.setattr(
        client, "_conditional_shutdown", lambda *_args, **_kwargs: actions.append("stop")
    )

    with pytest.raises(ApplicationRuntimeStaleClient) as error:
        client.ensure_running()

    assert actions == []
    assert StartupCoordinator("shop").read() is None
    assert error.value.code == "application_runtime_stale_client"
    assert error.value.status == "stale_client"
    message = str(error.value)
    assert "digest-one" in message and "digest-two" in message
    assert "Restart the MCP client" in message
    assert "Stop it explicitly" not in message
    assert error.value.evidence["captured_artifact_identity"] == "digest-one"
    assert error.value.evidence["installed_artifact_identity"] == "digest-two"
    assert error.value.evidence["running_artifact_identity"] == "digest-two"
    assert error.value.evidence["runtime_id"] == "current"
    assert error.value.evidence["client_pid"] == os.getpid()
    [line] = _stale_client_log(client)
    assert line["event"] == "application_runtime_stale_client"
    assert line["app_name"] == "shop"
    assert {key: line[key] for key in error.value.evidence} == error.value.evidence
    mode = stat.S_IMODE(runtime_paths.client_log_file(client.home).stat().st_mode)
    assert mode == 0o600


def test_stale_client_does_not_start_a_runtime_when_none_is_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=1)
    captured, installed, _other = _content_identities(client)
    client.runtime_identity = captured
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)
    monkeypatch.setattr(
        client, "observe", lambda **_kwargs: RuntimeObservation(RuntimeStatus.ABSENT)
    )
    spawns: list[bool] = []
    monkeypatch.setattr(client, "_spawn_service", lambda _attempt: spawns.append(True))

    with pytest.raises(ApplicationRuntimeStaleClient, match="no generation is running") as error:
        client.ensure_running()

    assert spawns == []
    assert error.value.evidence["running_artifact_identity"] is None
    assert StartupCoordinator("shop").read() is None


def test_installed_identity_check_does_not_consume_the_startup_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    # The identity check takes longer than the whole budget. The budget is longer than the
    # unreachable grace period, so the result does not depend on how fast the startup lock
    # and record files answer.
    client = ApplicationRuntimeClient(app_name="shop", startup_timeout_seconds=3.0)
    captured = dict(client.runtime_identity)
    lookups: list[str] = []

    def slow_installed_identity(name: str) -> dict[str, Any]:
        lookups.append(name)
        time.sleep(3.5)
        return captured

    monkeypatch.setattr(runtime_client, "application_runtime_identity", slow_installed_identity)
    monkeypatch.setattr(
        client,
        "observe",
        lambda **_kwargs: RuntimeObservation(
            RuntimeStatus.ACTIVE_UNREACHABLE,
            lock_held=True,
            lock_owner_pid=999_999,
            endpoint_state="valid_closed",
            last_error="connection refused",
        ),
    )

    with pytest.raises(ApplicationRuntimeStartupError) as raised:
        client.ensure_running()

    assert raised.value.code == "application_runtime_active_unreachable"
    assert lookups == ["shop"]


def test_stale_client_never_replaces_a_generation_it_cannot_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    captured, installed, running = _content_identities(client)
    client.runtime_identity = captured
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)

    with pytest.raises(ApplicationRuntimeStaleClient) as error:
        client.assert_replacement_allowed(_ready_generation(running))

    assert error.value.evidence["running_artifact_identity"] == "digest-3"


def test_current_client_replaces_older_content_of_the_same_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    running, installed, _other = _content_identities(client)
    client.runtime_identity = installed
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)

    assert client.assert_replacement_allowed(_ready_generation(running)) is None
    assert not runtime_paths.client_log_file(client.home).exists()


def test_replacement_rejects_fingerprint_that_does_not_match_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    installed, _running, _other = _content_identities(client)
    client.runtime_identity = installed
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)
    ready = {**_ready_generation(installed), "runtime_fingerprint": "forged"}

    with pytest.raises(ApplicationRuntimeError, match="does not match its runtime identity"):
        client.assert_replacement_allowed(ready)


def test_stale_client_log_rotates_at_its_size_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.setattr(runtime_client, "_CLIENT_LOG_MAX_BYTES", 64)
    client = ApplicationRuntimeClient(app_name="shop")
    captured, installed, _other = _content_identities(client)
    client.runtime_identity = captured
    monkeypatch.setattr(runtime_client, "application_runtime_identity", lambda _name: installed)

    for _attempt in range(2):
        with pytest.raises(ApplicationRuntimeStaleClient):
            client.assert_replacement_allowed(_ready_generation(installed))

    log_file = runtime_paths.client_log_file(client.home)
    assert len(_stale_client_log(client)) == 1
    rotated = log_file.with_name(log_file.name + ".1")
    assert len(rotated.read_text(encoding="utf-8").splitlines()) == 1


def test_conditional_shutdown_does_not_kill_replaced_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    observed = {
        "runtime_id": "old",
        "runtime_fingerprint": "old-fingerprint",
    }
    monkeypatch.setattr(
        client,
        "_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ApplicationRuntimeConflict("runtime generation changed")
        ),
    )

    assert client._conditional_shutdown(observed, reason="runtime_stop") is False


def test_normal_operations_reject_incompatible_service_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    runtime_paths.service_info_file(client.home).write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "api_version": APPLICATION_RUNTIME_API_VERSION,
                "app_name": "shop",
                "runtime_identity": client.runtime_identity,
                "runtime_fingerprint": "other-generation",
                "artifact_identity": client.artifact_identity,
                "runtime_id": _RUNTIME_A,
                "pid": os.getpid(),
                "process_started_at": 123.0,
                "url": "http://127.0.0.1:1234",
                "token": "s" * 32,
                "schema_attestation": {"verified": True},
            }
        ),
        encoding="utf-8",
    )
    runtime_paths.service_info_file(client.home).chmod(0o600)

    with pytest.raises(ApplicationRuntimeError, match="incompatible"):
        client._service_info()
    assert client._service_info(allow_incompatible=True).token == "s" * 32


def test_service_metadata_requires_canonical_runtime_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path)
    client = ApplicationRuntimeClient(app_name="shop")
    client.home.mkdir(parents=True)
    runtime_paths.service_info_file(client.home).write_text(
        json.dumps(
            {
                "source": "stackemic-application-runtime",
                "api_version": APPLICATION_RUNTIME_API_VERSION,
                "app_name": "shop",
                "runtime_identity": client.runtime_identity,
                "runtime_fingerprint": client.runtime_fingerprint,
                "artifact_identity": client.artifact_identity,
                "runtime_id": "not-a-runtime-id",
                "pid": os.getpid(),
                "process_started_at": 123.0,
                "url": "http://127.0.0.1:1234",
                "token": "s" * 32,
                "schema_attestation": {"verified": True},
            }
        ),
        encoding="utf-8",
    )
    runtime_paths.service_info_file(client.home).chmod(0o600)

    with pytest.raises(ApplicationRuntimeError, match="runtime identifier"):
        client._service_info()


class _RecordingCliRunner:
    def __init__(self) -> None:
        self.requests: list[CliRequest] = []

    async def run(self, request: CliRequest) -> dict[str, object]:
        self.requests.append(request)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    def snapshot(self) -> dict[str, int]:
        return {"processes": 0, "idle": 0, "stopped_total": 0}

    def shutdown(self) -> None:
        return None


@pytest.mark.asyncio
async def test_cli_request_carries_factory_revisions(tmp_path: Path) -> None:
    recorder = _RecordingCliRunner()
    runtime = _runtime([], cli_runner=recorder, factory_revisions={"pkg.Catalog": "fingerprint-1"})
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["status"],
                "workspace": str(tmp_path),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        )

    assert response.status_code == 200
    assert [request.factory_revisions for request in recorder.requests] == [
        {"pkg.Catalog": FactoryRevisionSnapshot("fingerprint-1", b"data")}
    ]


@pytest.mark.asyncio
async def test_cli_request_without_a_factory_service_carries_no_revisions(
    tmp_path: Path,
) -> None:
    recorder = _RecordingCliRunner()
    runtime = _runtime([], cli_runner=recorder)
    del runtime.stackemic.factories
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        response = await client.post(
            "/_stackemic/runtime/cli",
            headers={"Authorization": "Bearer secret"},
            json={
                "argv": ["status"],
                "workspace": str(tmp_path),
                "environment": {},
                "queue_timeout_seconds": 30,
            },
        )

    assert response.status_code == 200
    assert [request.factory_revisions for request in recorder.requests] == [{}]


class _FakeNetwork:
    def __init__(self, running: bool = True) -> None:
        self.running = running
        self.refreshed = 0

    async def on_loop(self, opener):
        return await opener()

    async def revocations_changed(self) -> None:
        self.refreshed += 1


async def _post_revocations(runtime) -> httpx.Response:
    transport = httpx.ASGITransport(app=runtime)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        return await client.post(
            "/_stackemic/runtime/network/revocations",
            headers={"Authorization": "Bearer secret"},
        )


@pytest.mark.asyncio
async def test_the_revocation_route_refreshes_the_network() -> None:
    runtime = _runtime([])
    runtime.stackemic.network = _FakeNetwork()

    response = await _post_revocations(runtime)

    assert response.status_code == 200
    assert response.json() == {"refreshed": True}
    assert runtime.stackemic.network.refreshed == 1


@pytest.mark.asyncio
async def test_the_revocation_route_answers_404_without_a_network() -> None:
    runtime = _runtime([])
    runtime.stackemic.network = None

    response = await _post_revocations(runtime)

    assert response.status_code == 404
    assert response.json() == {"error": "the node network is disabled"}
