from __future__ import annotations

import asyncio
import time

import pytest
from stackemic.core.contracts.config import RouteOptions, RouteSpec
from stackemic.core.errors import ConcurrencyLimitError
from stackemic.core.execution.policies.engine import PolicyEngine
from stackemic.runtime.serve.execution.resilience import (
    RouteResilienceController,
    resolve_route_resilience,
)


def _timed_route(timeout_seconds: float) -> RouteSpec:
    return RouteSpec(
        id="Store:POST:/store",
        owner="Store",
        path="/store",
        http_method="POST",
        method_name="write",
        handler=lambda self: None,
        options=RouteOptions(
            policies={"resilience": {"enabled": True, "timeout_seconds": timeout_seconds}}
        ),
    )


@pytest.mark.parametrize("route_timeout", [120.0, 0.5])
def test_a_route_timeout_replaces_the_application_request_timeout(route_timeout: float) -> None:
    resilience = resolve_route_resilience(
        PolicyEngine.with_defaults(),
        _timed_route(route_timeout),
        request_timeout_seconds=30.0,
    )

    assert resilience.timeout_seconds == route_timeout


@pytest.mark.asyncio
async def test_capacity_wait_has_stable_typed_error_and_recovers() -> None:
    controller = RouteResilienceController()
    lease = await controller.acquire(
        "route",
        max_concurrency=1,
        deadline=time.monotonic() + 1,
    )

    with pytest.raises(ConcurrencyLimitError) as raised:
        await controller.acquire(
            "route",
            max_concurrency=1,
            deadline=time.monotonic() + 0.01,
        )

    assert raised.value.code == "concurrency_limit_exceeded"
    assert raised.value.status == 503
    assert raised.value.details == {"route_id": "route", "max_concurrency": 1}

    lease.release()
    recovered = await controller.acquire(
        "route",
        max_concurrency=1,
        deadline=time.monotonic() + 0.1,
    )
    recovered.release()


@pytest.mark.asyncio
async def test_cancelled_capacity_waiter_does_not_consume_future_capacity() -> None:
    controller = RouteResilienceController()
    active = await controller.acquire(
        "route",
        max_concurrency=1,
        deadline=time.monotonic() + 1,
    )
    waiting = asyncio.create_task(
        controller.acquire(
            "route",
            max_concurrency=1,
            deadline=time.monotonic() + 1,
        )
    )
    await asyncio.sleep(0.01)

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    active.release()

    recovered = await controller.acquire(
        "route",
        max_concurrency=1,
        deadline=time.monotonic() + 0.1,
    )
    recovered.release()


@pytest.mark.asyncio
async def test_capacity_isolated_by_project_and_application_owner() -> None:
    controller = RouteResilienceController()
    first = await controller.acquire(
        "Surface.run",
        project_key="root-project",
        application_id="first",
        max_concurrency=1,
        deadline=time.monotonic() + 1,
    )

    second = await controller.acquire(
        "Surface.run",
        project_key="root-project",
        application_id="second",
        max_concurrency=1,
        deadline=time.monotonic() + 0.1,
    )

    second.release()
    first.release()


@pytest.mark.asyncio
async def test_forget_drops_a_bulkhead_so_capacity_can_change() -> None:
    controller = RouteResilienceController()
    lease = await controller.acquire(
        "route",
        max_concurrency=1,
        deadline=time.monotonic() + 1,
    )
    lease.release()

    with pytest.raises(RuntimeError, match="conflicting max_concurrency"):
        await controller.acquire(
            "route",
            max_concurrency=2,
            deadline=time.monotonic() + 1,
        )

    controller.forget(frozenset({"route"}))
    resized = await controller.acquire(
        "route",
        max_concurrency=2,
        deadline=time.monotonic() + 1,
    )
    resized.release()
