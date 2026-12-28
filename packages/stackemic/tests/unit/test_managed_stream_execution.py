from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import MagicMock

import pytest
from stackemic.adapters.sdk import RuntimeBindings
from stackemic.core.context.endpoint import (
    clear_current_endpoint_context,
    get_current_endpoint_context,
)
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.core.execution.contracts import ExecutionStreamError
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.core.session import Session
from stackemic.runtime.serve.execution import ExecutionRequest, RouteExecutor
from stackemic.vectors.proxy import Vectors


@dataclass
class _StreamLedger:
    commits: int = 0
    rollbacks: int = 0
    closes: int = 0
    exits: list[type[BaseException] | None] = field(default_factory=list)
    callbacks: list[str] = field(default_factory=list)


class _StreamSession:
    def __init__(self, ledger: _StreamLedger) -> None:
        self.ledger = ledger

    def commit(self) -> None:
        self.ledger.commits += 1

    def rollback(self) -> None:
        self.ledger.rollbacks += 1

    def close(self) -> None:
        self.ledger.closes += 1


class _StreamSessionContext:
    def __init__(self, ledger: _StreamLedger) -> None:
        self.ledger = ledger
        self.session = _StreamSession(ledger)

    def __enter__(self) -> _StreamSession:
        return self.session

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: Any,
    ) -> bool:
        self.ledger.exits.append(exc_type)
        self.session.close()
        return False


def _stream_executor(
    handler: Any,
    ledger: _StreamLedger,
    vector_backend: object,
) -> tuple[RouteExecutor, RouteSpec]:
    route = RouteSpec(
        id="ManagedStream:GET:/stream",
        owner="ManagedStream",
        path="/stream",
        http_method="GET",
        method_name="stream",
        handler=handler,
    )
    route.options.stream = True
    config = ConfigGraph()
    config._handlers[route.id] = handler
    app = SimpleNamespace(
        name="managed-stream",
        ctx={},
        vector_backend=vector_backend,
    )
    executor = RouteExecutor(
        config=config,
        bindings=RuntimeBindings(
            session_dependency=lambda: _StreamSessionContext(ledger),
            policy_engine=PolicyEngine.with_defaults(),
            events_api=MagicMock(),
            audit_api=MagicMock(),
            handler_wrappers=(),
            error_mapper=None,
            backend_name="sqlite",
        ),
        default_max_body_bytes=1024 * 1024,
        app_ref=app,
    )
    return executor, route


def _request(route: RouteSpec) -> ExecutionRequest:
    return ExecutionRequest(
        route_spec=route,
        payload={},
        request_id="stream-request-id",
        state={"app_name": "managed-stream"},
    )


@pytest.fixture(autouse=True)
def _clear_stream_contexts() -> None:
    Session.clear()
    Vectors.clear()
    clear_current_endpoint_context()
    yield
    Session.clear()
    Vectors.clear()
    clear_current_endpoint_context()


@pytest.mark.asyncio
async def test_stream_scope_stays_bound_until_exhaustion_without_an_explicit_commit() -> None:
    ledger = _StreamLedger()
    vector_backend = object()
    observations: list[dict[str, Any]] = []

    async def handler(self) -> AsyncIterator[dict[str, int]]:
        self.transaction.before_commit(ledger.callbacks.append, "done")
        for value in range(1):
            observations.append(
                {
                    "session": Session.require_bound(),
                    "vectors": Vectors.get(),
                    "endpoint": get_current_endpoint_context(),
                    "transaction": self.transaction,
                    "self": self,
                }
            )
            yield {"value": value}

    executor, route = _stream_executor(handler, ledger, vector_backend)
    result = await executor.execute(_request(route))

    assert ledger.commits == 0
    assert ledger.callbacks == []
    assert ledger.closes == 0
    chunks = [chunk async for chunk in result.chunks]

    assert chunks == [
        {"value": 0},
    ]
    assert ledger.commits == 0
    assert ledger.rollbacks == 0
    assert ledger.closes == 1
    assert ledger.exits == [None]
    assert ledger.callbacks == []
    assert len(observations) == 1
    assert all(observation["vectors"] is vector_backend for observation in observations)
    assert all(observation["endpoint"] is observation["self"] for observation in observations)
    assert all(
        observation["transaction"] is observation["self"].transaction
        for observation in observations
    )
    assert Session.get() is None
    assert Vectors.get() is None
    assert get_current_endpoint_context() is None


@pytest.mark.asyncio
async def test_stream_iteration_failure_rolls_back_and_skips_callbacks() -> None:
    ledger = _StreamLedger()

    async def handler(self) -> AsyncIterator[int]:
        self.transaction.before_commit(ledger.callbacks.append, "must-not-run")
        yield 1
        raise RuntimeError("iteration failed")

    executor, route = _stream_executor(handler, ledger, object())
    result = await executor.execute(_request(route))
    chunks: list[object] = []
    with pytest.raises(ExecutionStreamError):
        async for chunk in result.chunks:
            chunks.append(chunk)

    assert chunks == [1]
    assert ledger.commits == 0
    assert ledger.rollbacks == 1
    assert ledger.closes == 1
    assert ledger.exits == [RuntimeError]
    assert ledger.callbacks == []


@pytest.mark.asyncio
async def test_stream_close_is_cancellation_and_rolls_back() -> None:
    ledger = _StreamLedger()

    async def handler(self) -> AsyncIterator[int]:
        self.transaction.before_commit(ledger.callbacks.append, "must-not-run")
        yield 1
        yield 2

    executor, route = _stream_executor(handler, ledger, object())
    result = await executor.execute(_request(route))

    assert await anext(result.chunks) == 1
    await result.chunks.aclose()

    assert ledger.commits == 0
    assert ledger.rollbacks == 1
    assert ledger.closes == 1
    assert ledger.exits == [asyncio.CancelledError]
    assert ledger.callbacks == []
