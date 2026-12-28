"""Startup policy of the Python HTTP client.

A request is sent again, within `startup_timeout`, only when it did not run:
a 503 runtime_not_ready answer, a refused connection, or a network failure of
an idempotent request.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from stackemic.client import (
    StackemicClientOptions,
    StackemicHttpError,
    StackemicNetworkError,
    StackemicStartupFailedError,
    StackemicStartupTimeoutError,
)
from stackemic.client import transport as transport_module
from stackemic.client.transport import _HttpCaller

BASE_URL = "http://127.0.0.1:8000/api"
METHOD_MAP = {
    "get": {"http_method": "GET", "path": "/items/get"},
    "create": {"http_method": "POST", "path": "/items/create"},
}


@dataclass
class _Response:
    status_code: int
    body: Any = None
    headers: dict[str, str] = field(default_factory=lambda: {"content-type": "application/json"})

    @property
    def content(self) -> bytes:
        return b"" if self.body is None else json.dumps(self.body).encode("utf-8")

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")

    def json(self) -> Any:
        return json.loads(self.content)


def _not_ready(code: str = "runtime_not_ready", retry_after: str | None = "1") -> _Response:
    headers = {"content-type": "application/json"}
    if retry_after is not None:
        headers["retry-after"] = retry_after
    return _Response(
        503, {"detail": {"code": code, "message": "Runtime startup incomplete."}}, headers
    )


class _Client:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def request(self, method: str, url: str, **_kwargs: Any) -> Any:
        self.calls += 1
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@dataclass
class _Clock:
    now: float = 100.0
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    # Replace only the module-local time reference, never the shared time module.
    monkeypatch.setattr(
        transport_module, "time", SimpleNamespace(monotonic=fake.monotonic, sleep=fake.sleep)
    )
    return fake


def _caller(client: _Client, **options: Any) -> _HttpCaller:
    return _HttpCaller(client, METHOD_MAP, BASE_URL, StackemicClientOptions(**options))


def _refused() -> httpx.ConnectError:
    return httpx.ConnectError("[Errno 111] Connection refused")


def test_waits_for_retry_after_while_the_runtime_is_not_ready(clock: _Clock) -> None:
    client = _Client(_not_ready(), _Response(200, [{"id": 1}]))

    assert _caller(client).get() == [{"id": 1}]
    assert client.calls == 2
    assert clock.sleeps == [1.0]


def test_sends_a_post_again_only_because_the_runtime_did_not_run_it(clock: _Clock) -> None:
    client = _Client(_refused(), _not_ready(), _Response(200, {"id": 7}))

    assert _caller(client).create(name="a") == {"id": 7}
    assert client.calls == 3
    assert clock.sleeps == [0.25, 1.0]


def test_does_not_send_a_post_again_after_a_failure_that_may_have_reached_the_runtime(
    clock: _Clock,
) -> None:
    client = _Client(httpx.ReadError("connection reset"))

    with pytest.raises(StackemicNetworkError):
        _caller(client).create(name="a")
    assert client.calls == 1
    assert clock.sleeps == []


def test_waits_on_a_network_failure_for_an_idempotent_method(clock: _Clock) -> None:
    client = _Client(httpx.ReadError("connection reset"), _Response(200, []))

    assert _caller(client).get() == []
    assert client.calls == 2


def test_does_not_wait_on_an_error_that_is_not_a_transport_failure(clock: _Clock) -> None:
    client = _Client(ValueError("bad transport state"))

    with pytest.raises(StackemicNetworkError):
        _caller(client).get()
    assert client.calls == 1
    assert clock.sleeps == []


def test_raises_startup_timeout_when_the_runtime_is_not_ready_in_time(clock: _Clock) -> None:
    client = _Client(_not_ready())

    with pytest.raises(StackemicStartupTimeoutError) as raised:
        _caller(client, startup_timeout=2.5).get()

    error = raised.value
    assert error.code == "runtime_not_ready"
    assert error.timeout == 2.5
    assert str(error) == (
        "No ready Stackemic runtime at http://127.0.0.1:8000 after 2.5 s (runtime_not_ready). "
        "Start the backend, or increase startup_timeout."
    )
    assert isinstance(error.cause, StackemicHttpError)
    assert clock.sleeps == [1.0, 1.0, 0.5]
    assert client.calls == 4


def test_raises_startup_failed_at_once(clock: _Clock) -> None:
    client = _Client(_not_ready("runtime_startup_failed"))

    with pytest.raises(StackemicStartupFailedError) as raised:
        _caller(client).get()

    assert isinstance(raised.value, StackemicHttpError)
    assert raised.value.code == "runtime_startup_failed"
    assert "Read the backend log" in str(raised.value)
    assert client.calls == 1


def test_keeps_a_plain_503_as_an_http_error(clock: _Clock) -> None:
    client = _Client(_Response(503, {"detail": "busy"}))

    with pytest.raises(StackemicHttpError) as raised:
        _caller(client).get()

    assert type(raised.value) is StackemicHttpError
    assert client.calls == 1


def test_fails_fast_when_startup_timeout_is_none(clock: _Clock) -> None:
    client = _Client(_not_ready())

    with pytest.raises(StackemicHttpError) as raised:
        _caller(client, startup_timeout=None).get()

    assert raised.value.code == "runtime_not_ready"
    assert client.calls == 1


def test_startup_waits_do_not_use_retry_attempts(clock: _Clock) -> None:
    client = _Client(
        _not_ready(),
        _not_ready(),
        _not_ready(),
        _Response(500, {"detail": {"code": "boom", "message": "boom"}}),
        _Response(200, []),
    )

    assert _caller(client, retry_attempts=1, retry_statuses={500}, base_delay=0.0).get() == []
    assert client.calls == 5


def test_on_error_sees_only_the_final_startup_error(clock: _Clock) -> None:
    seen: list[type[BaseException]] = []
    client = _Client(_not_ready())

    with pytest.raises(StackemicStartupTimeoutError):
        _caller(
            client, startup_timeout=1.0, on_error=lambda ctx: seen.append(type(ctx.error))
        ).get()

    assert seen == [StackemicStartupTimeoutError]


def test_rejects_a_negative_startup_timeout() -> None:
    with pytest.raises(ValueError, match="startup_timeout"):
        StackemicClientOptions(startup_timeout=-1.0)
