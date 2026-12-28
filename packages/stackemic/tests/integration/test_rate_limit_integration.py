"""Integration tests for rate limiting hooks through the Starlette adapter.

Covers:
- 429 after rate limit exceeded
- Rate limit headers present in response
- Routes without rate_limit= skip the hook
- Headers returned by hook appear in response
"""

from __future__ import annotations

import pytest

pytest.importorskip("stackemic.adapters.starlette")

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import GET, BaseModel, Stack
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import RateLimitError

from ._helpers import make_public_app

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class RateLimitItem(Stack(BaseModel)):
    __tablename__ = "rate_items"

    @GET("", rate_limit="10/minute")
    def list(self):
        return [{"id": 1}]

    @GET("unlimited")
    def unlimited(self):
        """No rate_limit on this route."""
        return {"throttled": False}


# ---------------------------------------------------------------------------
# Rate limit hooks
# ---------------------------------------------------------------------------

_call_counts: dict[str, int] = {}


def counting_rate_limiter(spec: RouteSpec, request, config) -> dict[str, str]:
    """Rate limit hook that counts calls and rejects after 3."""
    key = f"{spec.owner}_{spec.method_name}"
    _call_counts[key] = _call_counts.get(key, 0) + 1
    count = _call_counts[key]
    limit = 3

    headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(max(0, limit - count)),
    }

    if count > limit:
        raise RateLimitError("Too many requests", retry_after=60)

    return headers


def always_reject(spec: RouteSpec, request, config) -> dict[str, str]:
    """Rate limit hook that always rejects."""
    raise RateLimitError("Rate limit exceeded")


# ---------------------------------------------------------------------------
# Tests: 429 after limit
# ---------------------------------------------------------------------------


class TestRateLimitError:
    """Rate limit hook returns 429 when limit exceeded."""

    def setup_method(self):
        _call_counts.clear()

    def test_429_after_limit(self):
        app = make_public_app(
            "rate_counting",
            stacks=[RateLimitItem],
            prefix="/api",
            rate_limit_policy=counting_rate_limiter,
        )
        client = TestClient(app.app, raise_server_exceptions=False)

        # First 3 requests should succeed
        for i in range(3):
            r = client.get("/api/rate_items")
            assert r.status_code == 200, f"Request {i + 1} should succeed"

        # 4th request should be rate limited
        r = client.get("/api/rate_items")
        assert r.status_code == 429
        body = r.json()
        assert body["detail"]["code"] == "rate_limited"

    def test_always_reject_returns_429(self):
        app = make_public_app(
            "rate_reject",
            stacks=[RateLimitItem],
            prefix="/api",
            rate_limit_policy=always_reject,
        )
        client = TestClient(app.app, raise_server_exceptions=False)
        r = client.get("/api/rate_items")
        assert r.status_code == 429


# ---------------------------------------------------------------------------
# Tests: Rate limit headers
# ---------------------------------------------------------------------------


class TestRateLimitHeaders:
    """Rate limit headers from hook appear in response."""

    def setup_method(self):
        _call_counts.clear()

    def test_headers_present_on_success(self):
        app = make_public_app(
            "rate_headers",
            stacks=[RateLimitItem],
            prefix="/api",
            rate_limit_policy=counting_rate_limiter,
        )
        client = TestClient(app.app)

        r = client.get("/api/rate_items")
        assert r.status_code == 200
        assert r.headers.get("x-ratelimit-limit") == "3"
        assert r.headers.get("x-ratelimit-remaining") == "2"

    def test_headers_decrement(self):
        app = make_public_app(
            "rate_headers_dec",
            stacks=[RateLimitItem],
            prefix="/api",
            rate_limit_policy=counting_rate_limiter,
        )
        client = TestClient(app.app)

        r1 = client.get("/api/rate_items")
        assert r1.headers.get("x-ratelimit-remaining") == "2"

        r2 = client.get("/api/rate_items")
        assert r2.headers.get("x-ratelimit-remaining") == "1"

        r3 = client.get("/api/rate_items")
        assert r3.headers.get("x-ratelimit-remaining") == "0"


# ---------------------------------------------------------------------------
# Tests: Routes without rate_limit skip hook
# ---------------------------------------------------------------------------


class TestNoRateLimitRoute:
    """Routes without rate_limit= skip the rate limit hook."""

    def setup_method(self):
        _call_counts.clear()

    def test_unlimited_route_bypasses_rate_limiter(self):
        app = make_public_app(
            "rate_unlimited",
            stacks=[RateLimitItem],
            prefix="/api",
            rate_limit_policy=always_reject,
        )
        client = TestClient(app.app)

        # unlimited route has no rate_limit=, so hook should be skipped
        r = client.get("/api/rate_items/unlimited")
        assert r.status_code == 200
        assert r.json() == {"throttled": False}
