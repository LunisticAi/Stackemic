"""Frames between two processes: replies, order, and the end of the other side."""

from __future__ import annotations

import multiprocessing
import pickle
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from stackemic.runtime.workers.line import LineClosed, WorkerLine


class _Codec:
    def encode(self, value: Any) -> bytes:
        return pickle.dumps(value)

    def decode(self, data: bytes) -> Any:
        return pickle.loads(data)


class _Side:
    """One end of a line that records frames and answers requests with ``answer``."""

    def __init__(self, connection: Any) -> None:
        self.frames: list[tuple[str, tuple[Any, ...]]] = []
        self.received = threading.Condition()
        self.closed = threading.Event()
        self.answer: Any = None
        self.line = WorkerLine(
            connection, _Codec(), on_frame=self._frame, on_closed=self.closed.set
        )

    def _frame(self, kind: str, values: tuple[Any, ...]) -> None:
        if kind == "request" and self.answer is not None:
            request_id, operation, args = values
            self.answer(request_id, operation, args)
            return
        with self.received:
            self.frames.append((kind, values))
            self.received.notify_all()

    def wait_for(self, count: int) -> list[tuple[str, tuple[Any, ...]]]:
        with self.received:
            assert self.received.wait_for(lambda: len(self.frames) >= count, timeout=10)
            return list(self.frames)


@pytest.fixture
def sides() -> Iterator[tuple[_Side, _Side]]:
    first, second = multiprocessing.get_context("spawn").Pipe()
    left, right = _Side(first), _Side(second)
    left.line.start("stackemic-test-left")
    right.line.start("stackemic-test-right")
    yield left, right
    left.line.close()
    right.line.close()


def test_replies_match_their_requests_under_parallel_use(sides) -> None:
    left, right = sides
    right.answer = lambda request_id, operation, args: right.line.reply(
        request_id, f"{operation}:{args[0]}"
    )

    with ThreadPoolExecutor(max_workers=50) as threads:
        results = list(
            threads.map(lambda n: left.line.request("echo", n).result(timeout=10), range(500))
        )

    assert results == [f"echo:{n}" for n in range(500)]


def test_an_error_reply_raises_in_the_requester(sides) -> None:
    left, right = sides
    right.answer = lambda request_id, _operation, _args: right.line.reply(
        request_id, error=KeyError("missing")
    )

    with pytest.raises(KeyError, match="missing"):
        left.line.request("read").result(timeout=10)


def test_frames_keep_their_order(sides) -> None:
    left, right = sides

    for number in range(200):
        left.line.send("chunk", number)
    left.line.notify("done", 1)

    frames = right.wait_for(201)
    assert frames[:200] == [("chunk", (number,)) for number in range(200)]
    assert frames[200] == ("notify", ("done", (1,)))


def test_the_end_of_the_pipe_fails_every_open_request(sides) -> None:
    left, right = sides
    pending = [left.line.request("never", n) for n in range(10)]
    right.wait_for(10)

    right.line.close()

    for future in pending:
        with pytest.raises(LineClosed):
            future.result(timeout=10)
    assert left.closed.wait(10)
    with pytest.raises(LineClosed):
        left.line.send("call")


def test_a_frame_that_cannot_be_encoded_raises_in_the_sender(sides) -> None:
    left, right = sides

    with pytest.raises((pickle.PicklingError, AttributeError, TypeError)):
        left.line.send("call", lambda: None)
    left.line.send("call", "next")

    assert right.wait_for(1) == [("call", ("next",))]


def test_a_reply_that_cannot_be_encoded_reaches_the_requester_as_an_error(sides) -> None:
    left, right = sides
    right.answer = lambda request_id, _operation, _args: right.line.reply(request_id, lambda: None)

    with pytest.raises(RuntimeError, match="cannot be sent"):
        left.line.request("read").result(timeout=10)


def test_a_blocking_wait_on_the_reader_thread_is_refused(sides) -> None:
    left, right = sides
    errors: list[BaseException] = []
    done = threading.Event()

    def wait_on_reader(_request_id, _operation, _args) -> None:
        try:
            right.line.request("back").result()
        except RuntimeError as exc:
            errors.append(exc)
        done.set()

    right.answer = wait_on_reader
    left.line.request("go")

    assert done.wait(10)
    assert "reader thread" in str(errors[0])
