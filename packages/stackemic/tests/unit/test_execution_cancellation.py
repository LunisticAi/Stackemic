from __future__ import annotations

import threading
import time

import pytest
from stackemic.core.contracts.cancellation import ExecutionCancellation, request_timeout_failure
from stackemic.core.errors import (
    ExecutionCancelledError,
    PermissionDeniedError,
    RequestTimeoutError,
)


def test_cancel_runs_each_stop_callback_once_with_the_first_reason() -> None:
    cancellation = ExecutionCancellation()
    seen: list[str] = []
    cancellation.on_cancel(seen.append)

    cancellation.cancel("deadline")
    cancellation.cancel("shutdown")

    assert seen == ["deadline"]


def test_a_stop_callback_registered_after_cancel_runs_at_once() -> None:
    cancellation = ExecutionCancellation()
    cancellation.cancel("caller_cancelled")
    seen: list[str] = []

    cancellation.on_cancel(seen.append)

    assert seen == ["caller_cancelled"]


def test_a_removed_stop_callback_does_not_run() -> None:
    cancellation = ExecutionCancellation()
    seen: list[str] = []
    remove = cancellation.on_cancel(seen.append)

    remove()
    cancellation.cancel("deadline")

    assert seen == []


def test_a_failing_stop_callback_does_not_stop_the_others(caplog) -> None:
    cancellation = ExecutionCancellation()
    seen: list[str] = []

    def fail(_reason: str) -> None:
        raise RuntimeError("callback failed")

    cancellation.on_cancel(fail)
    cancellation.on_cancel(seen.append)
    cancellation.cancel("deadline")

    assert seen == ["deadline"]
    assert "callback failed" in caplog.text


def test_cancellation_without_deadline_or_request_does_not_stop() -> None:
    cancellation = ExecutionCancellation()

    assert cancellation.cancelled is False
    assert cancellation.reason is None
    assert cancellation.remaining_seconds is None
    cancellation.raise_if_cancelled()


def test_passed_deadline_raises_request_timeout_as_exception() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() - 1)

    assert cancellation.reason == "deadline"
    assert cancellation.remaining_seconds == 0.0
    with pytest.raises(RequestTimeoutError) as exc_info:
        cancellation.raise_if_cancelled()
    assert isinstance(exc_info.value, Exception)


def test_explicit_request_keeps_first_reason_and_raises_cancelled() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() + 60)

    cancellation.cancel("shutdown")
    cancellation.cancel("deadline")

    assert cancellation.reason == "shutdown"
    with pytest.raises(ExecutionCancelledError) as exc_info:
        cancellation.raise_if_cancelled()
    assert exc_info.value.status == 503
    assert exc_info.value.code == "execution_cancelled"


def test_deadline_request_from_runtime_raises_request_timeout() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() + 60)

    cancellation.cancel("deadline")

    with pytest.raises(RequestTimeoutError):
        cancellation.raise_if_cancelled()


def test_failure_without_cancellation_keeps_its_own_classification() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() + 60)

    assert cancellation.failure_for(RuntimeError("driver failed")) is None


def test_failure_after_deadline_reports_request_timeout_with_cause() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() - 1)
    original = RuntimeError("connection reset by cancelled query")

    failure = cancellation.failure_for(original)

    assert isinstance(failure, RequestTimeoutError)
    assert failure.status == 503
    assert failure.__cause__ is original


def test_failure_after_stop_request_reports_execution_cancelled_with_cause() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() + 60)
    cancellation.cancel("shutdown")
    original = RuntimeError("connection closed by shutdown")

    failure = cancellation.failure_for(original)

    assert isinstance(failure, ExecutionCancelledError)
    assert failure.__cause__ is original


def test_classified_failure_keeps_its_classification_after_deadline() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() - 1)

    assert cancellation.failure_for(PermissionDeniedError("denied")) is None


def test_request_timeout_failure_classifies_only_failures_after_deadline() -> None:
    original = RuntimeError("driver failed")
    expired = request_timeout_failure(original, deadline=time.monotonic() - 1)
    timeout = RequestTimeoutError("Request timed out")

    assert isinstance(expired, RequestTimeoutError)
    assert expired.__cause__ is original
    assert request_timeout_failure(original, deadline=time.monotonic() + 60) is None
    assert request_timeout_failure(original, deadline=None) is None
    assert request_timeout_failure(PermissionDeniedError("denied"), deadline=0.0) is None
    assert request_timeout_failure(timeout, deadline=None) is timeout


def test_a_completed_execution_refuses_every_later_stop() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() + 0.01)
    seen: list[str] = []
    cancellation.on_cancel(seen.append)

    cancellation.complete()
    time.sleep(0.02)

    assert cancellation.cancel("deadline") is False
    assert cancellation.reason is None
    cancellation.raise_if_cancelled()
    assert seen == []


def test_a_stop_that_came_first_refuses_the_completion() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() + 60)

    assert cancellation.cancel("shutdown") is True
    assert cancellation.cancel("deadline") is True

    with pytest.raises(ExecutionCancelledError):
        cancellation.complete()


def test_a_passed_deadline_refuses_the_completion() -> None:
    cancellation = ExecutionCancellation(deadline=time.monotonic() - 1)

    with pytest.raises(RequestTimeoutError):
        cancellation.complete()
    assert cancellation.cancel("deadline") is True


def test_a_stop_and_a_completion_at_the_same_time_have_one_winner() -> None:
    for _ in range(200):
        cancellation = ExecutionCancellation()
        start = threading.Barrier(2)
        stopped: list[bool] = []

        def stop() -> None:
            start.wait()
            stopped.append(cancellation.cancel("deadline"))

        thread = threading.Thread(target=stop)
        thread.start()
        start.wait()
        try:
            cancellation.complete()
            completed = True
        except RequestTimeoutError:
            completed = False
        thread.join()

        assert stopped == [not completed]
