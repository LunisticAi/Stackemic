"""The caller environment that a CLI request carries."""

from __future__ import annotations

import os

import pytest
from stackemic.runtime.application_service.caller_environment import (
    MAX_CALLER_ENVIRONMENT_BYTES,
    applied_caller_environment,
    caller_environment,
    caller_environment_digest,
    parse_caller_environment,
)


def test_caller_environment_drops_runtime_variables() -> None:
    environ = {"HOME": "/h", "STACKEMIC_CACHE_DIR": "/c", "stackemic_x": "y"}

    assert caller_environment(environ) == {"HOME": "/h"}


@pytest.mark.parametrize(
    "value",
    [None, [], {"A": 1}, {"": "x"}, {"A=B": "x"}, {"A": "x\0"}, {"STACKEMIC_X": "1"}],
)
def test_parse_rejects_invalid_environments(value: object) -> None:
    with pytest.raises(ValueError):
        parse_caller_environment(value)


def test_parse_rejects_an_environment_over_one_mebibyte() -> None:
    with pytest.raises(ValueError, match="exceeds 1 MiB"):
        parse_caller_environment({"A": "x" * MAX_CALLER_ENVIRONMENT_BYTES})


def test_digest_ignores_order_and_follows_values() -> None:
    digest = caller_environment_digest({"A": "1", "B": "2"})

    assert caller_environment_digest({"B": "2", "A": "1"}) == digest
    assert caller_environment_digest({"A": "1", "B": "3"}) != digest


def _set_runtime_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CALLER_PROBE", "runtime")
    monkeypatch.setenv("STACKEMIC_PROBE", "runtime")
    monkeypatch.setenv("ONLY_RUNTIME", "1")


def test_applied_environment_replaces_then_restores(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_runtime_variables(monkeypatch)

    with applied_caller_environment({"CALLER_PROBE": "caller"}):
        assert os.environ["CALLER_PROBE"] == "caller"
        assert os.environ["STACKEMIC_PROBE"] == "runtime"
        assert "ONLY_RUNTIME" not in os.environ

    assert os.environ["CALLER_PROBE"] == "runtime"
    assert os.environ["ONLY_RUNTIME"] == "1"


def test_applied_environment_restores_after_an_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_runtime_variables(monkeypatch)

    with pytest.raises(RuntimeError), applied_caller_environment({"CALLER_PROBE": "caller"}):
        raise RuntimeError("command failed")

    assert os.environ["CALLER_PROBE"] == "runtime"
    assert os.environ["ONLY_RUNTIME"] == "1"
