from __future__ import annotations

import pytest

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except Exception:
    STARLETTE_AVAILABLE = False

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.core.errors import RateLimitError
from stackemic.plugins.ratelimit import RateLimit
from stackemic.tooling.testing.helpers import testing_database_for

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


class ScopedRateLimitedModel(BaseModel):
    __tablename__ = "scoped_rate_limited"
    id: int

    @GET("", rate_limit=True)
    def list(self):
        return {"stack": "limited"}


class UnscopedModel(BaseModel):
    __tablename__ = "scoped_rate_open"
    id: int

    @GET("")
    def list(self):
        return {"stack": "open"}


def test_stack_scoped_rate_limit_applies_only_to_owned_routes():
    calls = {"count": 0}

    def limiter(spec, request, config):
        calls["count"] += 1
        if calls["count"] > 1:
            raise RateLimitError("Too many requests", retry_after=60)
        return {
            "X-RateLimit-Limit": "1",
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": "60",
        }

    LimitedStack = Stack(
        ScopedRateLimitedModel,
        plugins=[RateLimit(default_limit="1/min", limiter=limiter)],
    )
    OpenStack = Stack(UnscopedModel)

    app = Stackemic(
        "scoped-plugins",
        stacks=[LimitedStack, OpenStack],
        database=testing_database_for([ScopedRateLimitedModel, UnscopedModel]),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(app.app, raise_server_exceptions=False)

    first_limited = client.get("/api/scoped_rate_limited")
    second_limited = client.get("/api/scoped_rate_limited")
    open_route = client.get("/api/scoped_rate_open")

    assert first_limited.status_code == 200
    assert second_limited.status_code == 429
    assert open_route.status_code == 200
    assert open_route.json() == {"stack": "open"}
