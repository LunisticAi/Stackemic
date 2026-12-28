"""In-process stream routes yield handler values and raise typed errors."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any, AsyncIterator

import anyio
import pytest
from pydantic import BaseModel as PydanticModel
from stackemic import GET, STREAM, BaseModel, Stack, Stackemic
from stackemic.access import Access
from stackemic.errors import PermissionDeniedError, StackemicError
from stackemic.tooling.testing.helpers import testing_database_for
from starlette.testclient import TestClient

from ._helpers import make_public_app


class OutputGone(StackemicError):
    status = 410
    code = "output_gone"
    safe_to_expose = True

    def __init__(self, message: str = "output is gone") -> None:
        super().__init__(message)


READER = SimpleNamespace(granted=["streams.read"])
STRANGER = SimpleNamespace(granted=[])
ENDED: list[str] = []


class Counter(Stack(BaseModel)):
    @STREAM
    @GET("numbers", permissions=["streams.read"])
    async def numbers(self, count: int = 3) -> AsyncIterator[dict[str, Any]]:
        for offset in range(count):
            yield {"offset": offset, "data": base64.b64encode(bytes([offset])).decode()}

    @STREAM
    @GET("broken", permissions=["streams.read"])
    async def broken(self) -> AsyncIterator[dict[str, int]]:
        yield {"n": 0}
        yield {"n": 1}
        raise OutputGone()

    @STREAM
    @GET("early", permissions=["streams.read"])
    async def early(self) -> AsyncIterator[dict[str, int]]:
        raise OutputGone()
        yield {"n": 0}

    @STREAM
    @GET("secret", permissions=["streams.read"])
    async def secret(self) -> AsyncIterator[dict[str, int]]:
        yield {"n": 0}
        raise RuntimeError("secret")

    @STREAM
    @GET("tracked", permissions=["streams.read"])
    async def tracked(self) -> AsyncIterator[dict[str, int]]:
        try:
            yield {"n": 0}
            yield {"n": 1}
        finally:
            ENDED.append("tracked")

    @STREAM
    @GET("slow-setup", permissions=["streams.read"])
    async def slow_setup(self) -> AsyncIterator[dict[str, int]]:
        await anyio.sleep(0.3)

        async def _stream() -> AsyncIterator[dict[str, int]]:
            yield {"n": 0}

        return _stream()

    @STREAM
    @GET("slow-items", permissions=["streams.read"])
    async def slow_items(self) -> AsyncIterator[dict[str, int]]:
        async def _stream() -> AsyncIterator[dict[str, int]]:
            yield {"n": 0}
            await anyio.sleep(0.3)
            yield {"n": 1}

        return _stream()

    @GET("slow-plain", permissions=["streams.read"])
    async def slow_plain(self) -> dict[str, int]:
        await anyio.sleep(0.3)
        return {"n": 0}

    @GET("gone-plain", permissions=["streams.read"])
    async def gone_plain(self) -> dict[str, int]:
        raise OutputGone()

    @GET("secret-plain", permissions=["streams.read"])
    async def secret_plain(self) -> dict[str, int]:
        raise RuntimeError("secret")


def _app(**options: Any) -> Stackemic:
    return Stackemic(
        "in-process-streams",
        stacks=[Counter],
        prefix="/api",
        database=testing_database_for([Counter]),
        access=Access(permissions=("streams.read",)),
        **options,
    )


def _run(app: Stackemic, scenario: Any) -> Any:
    """Run `scenario` on the application resource loop, inside its lifespan."""

    with TestClient(app.app) as client:
        return client.portal.call(scenario)


async def _collect(stream: Any) -> list[Any]:
    return [item async for item in stream]


async def _drain_until_error(stream: Any) -> tuple[list[Any], BaseException]:
    items: list[Any] = []
    try:
        async for item in stream:
            items.append(item)
    except StackemicError as error:
        return items, error
    raise AssertionError("the stream did not fail")


def test_values_arrive_in_order() -> None:
    app = _app()

    async def scenario() -> list[Any]:
        return await _collect(await app.astack(Counter, principal=READER).numbers(count=3))

    assert _run(app, scenario) == [
        {"offset": index, "data": base64.b64encode(bytes([index])).decode()} for index in range(3)
    ]


def test_failure_after_items_raises_the_error_of_a_plain_call() -> None:
    app = _app()

    async def scenario() -> tuple[list[Any], BaseException, BaseException]:
        facade = app.astack(Counter, principal=READER)
        items, streamed = await _drain_until_error(await facade.broken())
        with pytest.raises(OutputGone) as plain:
            await facade.gone_plain()
        return items, streamed, plain.value

    items, streamed, plain = _run(app, scenario)

    assert items == [{"n": 0}, {"n": 1}]
    assert isinstance(streamed, OutputGone)
    assert (streamed.code, streamed.status, str(streamed)) == (
        plain.code,
        plain.status,
        str(plain),
    )


def test_failure_before_the_first_item_raises_without_items() -> None:
    app = _app()

    async def scenario() -> tuple[list[Any], BaseException]:
        return await _drain_until_error(await app.astack(Counter, principal=READER).early())

    items, error = _run(app, scenario)

    assert items == []
    assert isinstance(error, OutputGone)


def test_unexpected_failure_is_redacted_like_a_plain_call() -> None:
    app = _app()

    async def scenario() -> tuple[list[Any], BaseException, BaseException]:
        facade = app.astack(Counter, principal=READER)
        items, streamed = await _drain_until_error(await facade.secret())
        with pytest.raises(StackemicError) as plain:
            await facade.secret_plain()
        return items, streamed, plain.value

    items, streamed, plain = _run(app, scenario)

    assert items == [{"n": 0}]
    assert type(streamed) is type(plain)
    assert (streamed.code, streamed.status, str(streamed)) == (
        plain.code,
        plain.status,
        str(plain),
    )
    assert "secret" not in str(streamed)


def test_deadline_applies_before_readiness_only() -> None:
    app = _app(request_timeout_seconds=0.1)

    async def scenario() -> tuple[BaseException, BaseException, list[Any]]:
        facade = app.astack(Counter, principal=READER)
        with pytest.raises(StackemicError) as plain:
            await facade.slow_plain()
        with pytest.raises(StackemicError) as setup:
            await facade.slow_setup()
        return plain.value, setup.value, await _collect(await facade.slow_items())

    plain, setup, items = _run(app, scenario)

    assert type(setup) is type(plain)
    assert setup.code == plain.code == "request_timeout"
    assert items == [{"n": 0}, {"n": 1}]


def test_early_close_runs_the_handler_cleanup() -> None:
    ENDED.clear()
    app = _app()

    async def scenario() -> list[Any]:
        facade = app.astack(Counter, principal=READER)
        stream = await facade.tracked()
        async for _item in stream:
            break
        await stream.aclose()
        assert ENDED == ["tracked"]
        return await _collect(await facade.tracked())

    assert _run(app, scenario) == [{"n": 0}, {"n": 1}]


def test_a_caller_without_the_permission_is_refused_before_iteration() -> None:
    app = _app()

    async def scenario() -> None:
        with pytest.raises(PermissionDeniedError):
            await app.astack(Counter, principal=STRANGER).numbers(count=1)

    _run(app, scenario)


def test_sync_facade_yields_values_and_raises_the_typed_error() -> None:
    app = _app()
    with TestClient(app.app):
        facade = app.stack(Counter, principal=READER)
        assert list(facade.numbers(count=2)) == [
            {"offset": 0, "data": "AA=="},
            {"offset": 1, "data": "AQ=="},
        ]
        seen: list[Any] = []
        with pytest.raises(OutputGone):
            for item in facade.broken():
                seen.append(item)

    assert seen == [{"n": 0}, {"n": 1}]


def test_merged_child_yields_values_and_raises_the_typed_error() -> None:
    child = Stackemic(
        "stream-child",
        stacks=[Counter],
        database=testing_database_for([Counter]),
        access=Access(permissions=("streams.read",)),
    )
    root = Stackemic(
        "stream-root",
        stacks=[],
        prefix="/api",
        apps=[child],
        apps_modes={"stream-child": "merge"},
        database=testing_database_for([Counter]),
        access=Access(permissions=("streams.read",)),
    )

    async def scenario() -> tuple[list[Any], list[Any], BaseException]:
        facade = root.apps["stream-child"].astack(Counter, principal=READER)
        first = await _collect(await facade.numbers(count=1))
        items, error = await _drain_until_error(await facade.broken())
        return first, items, error

    first, items, error = _run(root, scenario)

    assert first == [{"offset": 0, "data": "AA=="}]
    assert items == [{"n": 0}, {"n": 1}]
    assert isinstance(error, OutputGone)


class Reading(PydanticModel):
    __serialization_exclude__ = {"hidden"}

    visible: int
    hidden: str = "private"


class Gauge(Stack(BaseModel)):
    @STREAM
    @GET("readings")
    async def readings(self) -> AsyncIterator[Reading]:
        yield Reading(visible=1)


def test_stream_items_use_the_response_serializer() -> None:
    app = make_public_app("in-process-gauge", stacks=[Gauge])
    route_path = next(route.path for route in app.config.routes if route.method_name == "readings")

    async def scenario() -> list[Any]:
        return await _collect(await app.astack(Gauge).readings())

    with TestClient(app.app) as client:
        body = client.get(route_path).text
        items = client.portal.call(scenario)

    assert 'data: {"visible": 1}' in body
    assert "private" not in body
    assert len(items) == 1
    assert isinstance(items[0], Reading)
