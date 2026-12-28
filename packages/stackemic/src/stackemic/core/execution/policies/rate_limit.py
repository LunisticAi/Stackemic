"""Rate-limit policy plugin."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from .contracts import PolicyContext, PolicyPlugin
from .normalize import _is_enabled


def _parse_rate_limit(value: str) -> Tuple[int, int]:
    raw = str(value or "").strip().lower()
    if "/" not in raw:
        raise ValueError(f"Invalid rate limit format: {value!r}")
    amount_raw, unit_raw = [part.strip() for part in raw.split("/", 1)]
    amount = int(amount_raw)
    if amount <= 0:
        raise ValueError(f"Rate limit amount must be > 0: {value!r}")

    unit = unit_raw.rstrip("s")
    unit_map = {
        "sec": 1,
        "second": 1,
        "min": 60,
        "minute": 60,
        "hour": 3600,
        "day": 86400,
    }
    seconds = unit_map.get(unit)
    if seconds is None:
        raise ValueError(f"Unsupported rate limit unit: {unit_raw!r}")
    return amount, seconds


class RateLimitPolicyPlugin(PolicyPlugin):
    name = "rate_limit"

    def __init__(
        self,
        limiter: Optional[Callable[[Any, Any, Dict[str, Any]], Optional[Dict[str, str]]]] = None,
    ):
        self._limiter = limiter

    def before(
        self, context: PolicyContext, config: Dict[str, Any]
    ) -> Optional[Dict[str, str]] | Any:
        if not _is_enabled(config, default=False):
            return None

        if self._limiter is None:
            raise RuntimeError("rate_limit_policy is required: Stackemic has no built-in limiter")

        resolved_config = dict(config)
        ownership = context.ownership
        if ownership is None:
            request_app = getattr(context.request, "app", None)
            app_state = getattr(request_app, "state", None)
            runtime = getattr(app_state, "stackemic_instance", None)
        else:
            runtime = None
        if ownership is None and runtime is not None:
            from stackemic.core.identity.ownership import resolve_endpoint_ownership

            ownership = resolve_endpoint_ownership(
                app=runtime,
                route_spec=context.route_spec,
                state={},
                request=context.request,
            )
        if ownership is not None:
            resolved_config["namespace"] = ownership.to_dict()
        return self._limiter(context.route_spec, context.request, resolved_config)
