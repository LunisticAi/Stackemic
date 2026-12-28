from __future__ import annotations

import json

import pytest
from stackemic.adapters.starlette.response import adapt_response
from stackemic.runtime.serve.execution.response import ExecutionResult


class _UnsupportedResponseValue:
    __slots__ = ()


def test_204_execution_result_returns_empty_response() -> None:
    response = adapt_response(ExecutionResult(status=204, data=None))
    assert response.status_code == 204


def test_json_execution_result_preserves_status_headers_and_body() -> None:
    response = adapt_response(
        ExecutionResult(
            status=201,
            data={"created": True},
            headers={"x-request-id": "request-1"},
        )
    )

    assert response.status_code == 201
    assert response.headers["x-request-id"] == "request-1"
    assert json.loads(response.body) == {"created": True}


def test_json_execution_result_rejects_unsupported_objects() -> None:
    with pytest.raises(TypeError, match="not JSON serializable"):
        adapt_response(ExecutionResult(status=200, data={"value": _UnsupportedResponseValue()}))
