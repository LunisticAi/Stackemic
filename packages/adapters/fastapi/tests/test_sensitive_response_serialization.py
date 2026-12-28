from __future__ import annotations

import json

from stackemic.adapters.fastapi.response import adapt_response
from stackemic.plugins.auth import BaseAPIKey
from stackemic.runtime.serve.execution.response import ExecutionResult


class _FastAPIResponseAPIKey(BaseAPIKey):
    __tablename__ = "fastapi_sensitive_response_api_keys"


def test_fastapi_response_never_serializes_api_key_hashes() -> None:
    api_key = _FastAPIResponseAPIKey(
        id=1,
        key_locator="0123456789abcdef",
        key_hash="fastapi-key-hash-secret",
        name="Production",
        user_id=7,
        is_active=True,
    )

    response = adapt_response(ExecutionResult(status=200, data={"items": [{"api_key": api_key}]}))
    payload = json.loads(response.body)

    assert payload["items"][0]["api_key"]["key_locator"] == "0123456789abcdef"
    assert payload["items"][0]["api_key"]["name"] == "Production"
    assert "key_hash" not in payload["items"][0]["api_key"]
    assert b"fastapi-key-hash-secret" not in response.body


def test_fastapi_response_reuses_prepared_response() -> None:
    prepared = adapt_response(ExecutionResult(status=202, data={"prepared": True}))

    response = adapt_response(
        ExecutionResult(
            status=202,
            data={"must-not-be-serialized": object()},
            prepared_response=prepared,
        )
    )

    assert response is prepared
