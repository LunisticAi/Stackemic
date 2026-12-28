from __future__ import annotations

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_surface_defaults_to_class_name_with_primary():
    """A Stack(BaseModel) without __route__ gets its route base from __tablename__
    or the lowercase class name.  For Ops (no __tablename__), the route
    should be /api/ops."""

    class Foo(Stack(BaseModel)):
        __tablename__ = "foo_sdr"

        def get(self):
            return {"ok": True}

    class Ops(Stack(BaseModel)):
        @GET("")
        def get(self):
            return {"ok": True}

    sf = Stackemic(
        "app", stacks=[Foo, Ops], prefix="/api", database=testing_database_for([Foo, Ops])
    )
    route_paths = {r.path for r in sf.config.routes}
    assert "/api/ops" in route_paths, f"Expected /api/ops in {route_paths}"


def test_hybrid_surface_defaults_to_class_name():
    """A surface/hybrid model should route under its own class name."""

    class Runs(Stack(BaseModel)):
        __tablename__ = "runs_sdr"

        def get(self):
            return {"ok": True}

    class Conversation(Stack(BaseModel)):
        @GET("stream/{id}")
        def stream(self, id: str):
            return {"id": id}

    sf = Stackemic(
        "app",
        stacks=[Runs, Conversation],
        prefix="/api",
        database=testing_database_for([Runs, Conversation]),
    )
    route_paths = {r.path for r in sf.config.routes}
    assert "/api/conversation/stream/{id}" in route_paths, (
        f"Expected /api/conversation/stream/{{id}} in {route_paths}"
    )
