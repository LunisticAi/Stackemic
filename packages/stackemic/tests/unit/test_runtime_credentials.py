"""The private control route that issues the credential of one MCP server."""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from stackemic.core.session import Session
from stackemic.runtime.application_service.asgi import ApplicationRuntimeASGI

PATH = "/_stackemic/runtime/credentials"
HEADERS = {
    "Authorization": "Bearer secret",
    "X-Stackemic-Artifact-Identity": "fingerprint",
}


class _Database:
    name = "sync"

    def close(self) -> None:
        return None


class _AsyncDatabase:
    name = "async"

    async def close(self) -> None:
        return None


def _runtime(
    *, server_credential: Any = None, application: Any = None, session_factory: Any = _Database
) -> ApplicationRuntimeASGI:
    mount = SimpleNamespace(
        path="/_stackemic/runtime/mcp/support",
        app=None,
        metadata={"server": "support"},
        credential=server_credential,
    )
    stackemic = SimpleNamespace(
        app=None,
        outputs={"fastmcp": SimpleNamespace(runtime_mounts=(mount,))},
        session_factory=session_factory,
        _auth_runtime=None if application is None else SimpleNamespace(issue_headers=application),
        _auth_runtimes={},
    )

    async def unused(*_args: Any) -> Any:
        raise AssertionError("not used")

    return ApplicationRuntimeASGI(
        stackemic=stackemic,
        app_name="shop",
        runtime_identity={},
        runtime_fingerprint="fingerprint",
        token="secret",
        base_url="http://127.0.0.1:1234",
        request_shutdown=lambda _reason: None,
        acquire_asgi_listener=unused,
        heartbeat_asgi_listener=unused,
        release_asgi_listener=unused,
        asgi_listeners=list,
        draining_asgi_listeners=list,
        cli_scheduler=SimpleNamespace(),  # type: ignore[arg-type]
        cli_runner=SimpleNamespace(),  # type: ignore[arg-type]
    )


def _post(
    runtime: ApplicationRuntimeASGI, body: Any, headers: dict[str, str] | None = None
) -> httpx.Response:
    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=runtime)
        async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
            return await client.post(
                PATH, json=body, headers=HEADERS if headers is None else headers
            )

    return asyncio.run(send())


def _bearer(value: str) -> Any:
    return lambda account: {"Authorization": f"Bearer {value}"}


SUPPORT = {"server": "support", "account": None}


def test_the_route_needs_the_runtime_token() -> None:
    response = _post(_runtime(server_credential=_bearer("x")), SUPPORT, headers={})

    assert response.status_code == 401


def test_the_issuer_of_the_server_wins_over_the_application() -> None:
    runtime = _runtime(server_credential=_bearer("server"), application=_bearer("application"))

    response = _post(runtime, SUPPORT)

    assert response.status_code == 200, response.text
    assert response.json() == {"headers": {"authorization": "Bearer server"}}


def test_a_sync_issuer_runs_with_a_session_outside_the_event_loop() -> None:
    seen: list[tuple[Any, str | None, bool]] = []

    def issue(account: str | None) -> dict[str, str]:
        seen.append((Session.name, account, threading.current_thread() is threading.main_thread()))
        return {"Authorization": "Bearer x"}

    runtime = _runtime(application=issue)

    response = _post(runtime, {"server": "support", "account": "ada@shop.example"})

    assert response.status_code == 200, response.text
    assert seen == [("sync", "ada@shop.example", False)]


def test_an_async_issuer_runs_with_a_session() -> None:
    seen: list[Any] = []

    async def issue(account: str | None) -> dict[str, str]:
        seen.append(Session.name)
        return {"Authorization": "Bearer x"}

    response = _post(_runtime(application=issue, session_factory=_AsyncDatabase), SUPPORT)

    assert response.status_code == 200, response.text
    assert seen == ["async"]


def test_a_sync_issuer_with_asynchronous_sessions_is_a_conflict() -> None:
    runtime = _runtime(application=_bearer("x"), session_factory=_AsyncDatabase)

    response = _post(runtime, SUPPORT)

    assert response.status_code == 409
    assert "async credential function" in response.json()["error"]


def test_no_issuer_is_a_conflict() -> None:
    response = _post(_runtime(), SUPPORT)

    assert response.status_code == 409
    assert "support" in response.json()["error"]


def test_an_unknown_server_is_not_found() -> None:
    response = _post(_runtime(), {"server": "other", "account": None})

    assert response.status_code == 404


def test_a_key_error_of_the_issuer_is_a_bad_request() -> None:
    def issue(account: str | None) -> dict[str, str]:
        raise KeyError(account or "ada@shop.example")

    response = _post(_runtime(application=issue), SUPPORT)

    assert response.status_code == 400
    assert "ada@shop.example" in response.json()["error"]


@pytest.mark.parametrize("failure", [LookupError, ValueError])
def test_an_issuer_error_is_a_bad_request(failure: type[Exception]) -> None:
    def issue(account: str | None) -> dict[str, str]:
        raise failure("No active user has this account.")

    response = _post(_runtime(application=issue), SUPPORT)

    assert response.status_code == 400
    assert response.json() == {"error": "No active user has this account."}


@pytest.mark.parametrize("body", [{}, {"server": 1}, {"server": "support", "account": 2}])
def test_a_wrong_body_is_a_bad_request(body: dict[str, Any]) -> None:
    assert _post(_runtime(application=_bearer("x")), body).status_code == 400


def test_headers_without_a_credential_are_refused() -> None:
    runtime = _runtime(application=lambda account: {"Accept": "text/plain"})

    response = _post(runtime, SUPPORT)

    assert response.status_code == 400
    assert "no credential header" in response.json()["error"]


def test_the_credential_is_not_logged(
    caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)

    response = _post(_runtime(application=_bearer("FAKE-CREDENTIAL")), SUPPORT)

    assert response.status_code == 200, response.text
    captured = capfd.readouterr()
    assert "FAKE-CREDENTIAL" not in f"{caplog.text}{captured.out}{captured.err}"
