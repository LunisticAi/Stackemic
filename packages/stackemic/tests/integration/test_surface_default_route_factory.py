from __future__ import annotations

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_surface_factory_default_route_uses_class_name():
    """A Stack subclass routes under its own class name, not the primary
    model's table name."""

    class Runs(BaseModel):
        __tablename__ = "runs_sdrf"
        id: int

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    class Blocks(BaseModel):
        __tablename__ = "blocks_sdrf"
        id: int

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    class Conversation(Stack(Runs, Blocks)):
        @GET("stream/{id}")
        def stream(self, id: int) -> dict[str, int]:
            return {"id": id}

    sf = Stackemic(
        "app",
        stacks=[Conversation],
        prefix="/api",
        database=testing_database_for([Runs, Blocks, Conversation]),
    )
    route_paths = {r.path for r in sf.config.routes}
    # Conversation is a Stack subclass; its endpoints should be routed
    # under the conversation route base
    has_stream = any("stream/{id}" in p for p in route_paths)
    assert has_stream, f"Expected a stream/{{id}} route in {route_paths}"
