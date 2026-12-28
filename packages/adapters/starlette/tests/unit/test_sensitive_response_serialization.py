from __future__ import annotations

import json

from stackemic.adapters.starlette.response import adapt_response
from stackemic.plugins.auth import BaseUser
from stackemic.runtime.serve.execution.response import ExecutionResult


class _StarletteResponseUser(BaseUser):
    __tablename__ = "starlette_sensitive_response_users"


def test_starlette_response_never_serializes_password_hashes() -> None:
    user = _StarletteResponseUser(
        id=1,
        email="user@example.com",
        hashed_password="starlette-password-hash-secret",
        is_active=True,
        is_superuser=False,
    )

    response = adapt_response(ExecutionResult(status=200, data={"items": [{"user": user}]}))
    payload = json.loads(response.body)

    assert payload["items"][0]["user"]["email"] == "user@example.com"
    assert payload["items"][0]["user"]["is_active"] is True
    assert "hashed_password" not in payload["items"][0]["user"]
    assert b"starlette-password-hash-secret" not in response.body
