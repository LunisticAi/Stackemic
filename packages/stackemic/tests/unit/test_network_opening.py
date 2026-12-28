from __future__ import annotations

import pytest
from stackemic.runtime.network.opening import PeerOpening


class Opened:
    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0

    async def __aenter__(self) -> "Opened":
        self.entered += 1
        return self

    async def __aexit__(self, *exc) -> None:
        self.exited += 1


def counting_opener():
    calls = []

    async def opener() -> Opened:
        calls.append(1)
        return Opened()

    return opener, calls


async def test_await_returns_the_opened_object():
    opener, calls = counting_opener()
    opening = PeerOpening(opener)
    opened = await opening
    assert isinstance(opened, Opened)
    assert calls == [1]


async def test_a_second_await_returns_the_same_object_and_opens_once():
    opener, calls = counting_opener()
    opening = PeerOpening(opener)
    first = await opening
    second = await opening
    assert first is second
    assert calls == [1]


async def test_async_with_enters_and_exits_the_opened_object():
    opener, calls = counting_opener()
    opening = PeerOpening(opener)
    async with opening as opened:
        assert opened.entered == 1
        assert opened.exited == 0
    assert opened.exited == 1
    assert calls == [1]


async def test_an_opener_error_propagates_from_both_forms():
    async def opener() -> Opened:
        raise RuntimeError("cannot open")

    with pytest.raises(RuntimeError, match="cannot open"):
        await PeerOpening(opener)
    with pytest.raises(RuntimeError, match="cannot open"):
        async with PeerOpening(opener):
            pass
