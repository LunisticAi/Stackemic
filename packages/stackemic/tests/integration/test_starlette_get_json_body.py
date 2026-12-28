"""Regression tests for Starlette adapter payload extraction security gates.

Ensures Stackemic's Starlette adapter rejects JSON bodies on GET requests.
"""

from __future__ import annotations

import pytest
from stackemic.tooling.testing.helpers import testing_database_for

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import GET, BaseModel, Stack, Stackemic


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_get_request_rejects_json_body_payload() -> None:
    class Posts(BaseModel):
        __tablename__ = "posts_get_json_body"
        id: int

        title: str

        @GET("")
        def list(self, title=None):
            return {"title": title}

    instance = Stackemic(
        "test_get_body",
        stacks=[Stack(Posts)],
        prefix="/api",
        cors=False,
        database=testing_database_for([Posts]),
    )
    client = TestClient(instance.app)

    r = client.request("GET", "/api/posts_get_json_body", json={"title": "hello"})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "body_not_allowed"
