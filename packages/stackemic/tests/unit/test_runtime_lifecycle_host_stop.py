from __future__ import annotations

import pytest
from stackemic.runtime.serve.lifecycle import STOP_REASONS, RuntimeLifecycle


def test_a_host_stop_request_without_a_host_changes_nothing() -> None:
    lifecycle = RuntimeLifecycle()

    assert lifecycle.request_host_stop("job_runtime_failed") is False
    assert lifecycle.stop_reason is None


def test_a_host_stop_request_goes_to_the_bound_host() -> None:
    lifecycle = RuntimeLifecycle()
    requested: list[str] = []
    lifecycle.bind_host_stop(requested.append)

    assert lifecycle.request_host_stop("job_runtime_failed") is True
    assert requested == ["job_runtime_failed"]


def test_a_host_stop_request_refuses_an_unknown_reason() -> None:
    lifecycle = RuntimeLifecycle()
    lifecycle.bind_host_stop(lambda _reason: None)

    with pytest.raises(ValueError, match="Unknown runtime stop reason"):
        lifecycle.request_host_stop("bored")  # type: ignore[arg-type]


def test_a_failed_job_runtime_is_a_stop_reason() -> None:
    assert "job_runtime_failed" in STOP_REASONS
