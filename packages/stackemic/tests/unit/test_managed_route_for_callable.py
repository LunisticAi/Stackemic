from __future__ import annotations

from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite


class Lookup(Stack(BaseModel)):
    __tablename__ = "route_lookup_rows"

    @GET("ping")
    async def ping(self):
        return {"ok": True}


def _plain_function() -> None:  # pragma: no cover - never called
    return None


def _app(tmp_path: Path) -> Stackemic:
    return Stackemic(
        "route-lookup",
        stacks=[Lookup],
        database=SQLite(str(tmp_path / "lookup.db")),
        project_root=tmp_path,
    )


def test_a_mounted_endpoint_method_resolves_to_its_route(tmp_path):
    app = _app(tmp_path)
    route = app._managed_execution.route_for_callable(Lookup.ping)
    assert route is not None
    assert route.id in {candidate.id for candidate in app.config.iter_routes()}


def test_a_plain_function_resolves_to_none(tmp_path):
    assert _app(tmp_path)._managed_execution.route_for_callable(_plain_function) is None


def test_a_non_callable_resolves_to_none(tmp_path):
    assert _app(tmp_path)._managed_execution.route_for_callable("Lookup.ping") is None
