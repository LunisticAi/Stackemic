import pytest
from stackemic.core.execution.policies.contracts import PolicyContext
from stackemic.core.execution.policies.rate_limit import RateLimitPolicyPlugin


class _Route:
    path = "/secure"


def test_rate_limit_requires_explicit_policy_plugin():
    plugin = RateLimitPolicyPlugin(limiter=None)
    context = PolicyContext(route_spec=_Route(), request=None)

    with pytest.raises(RuntimeError, match="rate_limit_policy is required"):
        plugin.before(context, {"enabled": True, "limit": "10/min"})


def test_rate_limit_uses_injected_limiter_only():
    def limiter(route_spec, request, config):
        return {
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "9",
            "X-RateLimit-Reset": "59",
        }

    plugin = RateLimitPolicyPlugin(limiter=limiter)
    context = PolicyContext(route_spec=_Route(), request=None)

    headers = plugin.before(context, {"enabled": True, "limit": "10/min"})
    assert headers == {
        "X-RateLimit-Limit": "10",
        "X-RateLimit-Remaining": "9",
        "X-RateLimit-Reset": "59",
    }
