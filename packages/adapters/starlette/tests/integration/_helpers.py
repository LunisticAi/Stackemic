from __future__ import annotations

from typing import Any

from stackemic import Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def make_public_app(name: str, *, stacks, **kwargs: Any) -> Stackemic:
    kwargs.setdefault("policy_defaults", {"auth": {"enabled": False}})
    kwargs.setdefault("auth_policy", lambda spec, request, config: None)
    kwargs.setdefault("database", testing_database_for(stacks))
    if "adapters" not in kwargs:
        from stackemic.adapters.starlette import StarletteAdapter

        kwargs["adapters"] = [StarletteAdapter()]
    return Stackemic(name, stacks=stacks, **kwargs)
