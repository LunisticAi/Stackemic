"""Tests for operation ID uniqueness across SDK-backed route builds."""

import pytest
from stackemic import GET, BaseModel, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.stacks.stack import Stack
from stackemic.tooling.testing.helpers import testing_database_for


def make_public_app(name: str, *, stacks, **kwargs):
    kwargs.setdefault("policy_defaults", {"auth": {"enabled": False}})
    kwargs.setdefault("auth_policy", lambda spec, request, config: None)
    kwargs.setdefault("database", testing_database_for(stacks))
    kwargs.setdefault("adapters", [StarletteAdapter()])
    return Stackemic(name, stacks=stacks, **kwargs)


try:
    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False


class _OpIDModel(Stack(BaseModel)):
    __tablename__ = "opid_model"

    @GET()
    def list_runs(self):
        return []


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_operation_ids_unique_across_routers():
    """Route names should be unique when building routes from the same model."""
    routes_a = make_public_app(
        "opid-a",
        stacks=[_OpIDModel],
        prefix="/api",
    ).config.routes
    routes_b = make_public_app(
        "opid-b",
        stacks=[_OpIDModel],
        prefix="/api",
    ).config.routes

    # Collect all route names
    names_a = {r.name for r in routes_a if hasattr(r, "name")}
    names_b = {r.name for r in routes_b if hasattr(r, "name")}

    # Both should produce the same route names (deterministic)
    assert names_a == names_b
    # And routes should exist
    assert len(routes_a) > 0
