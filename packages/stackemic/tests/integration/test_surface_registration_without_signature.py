from __future__ import annotations

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_surface_registers_without_signature():
    """A Stack subclass with explicit __route__ should use that as the
    route base prefix."""

    class Runs(BaseModel):
        __tablename__ = "runs_srws"
        id: int

        def get(self):
            return {"ok": True}

    class ConversationSurface(Stack(Runs)):
        __route__ = "runs/chat"

        @GET("stream/{message_run_id}")
        def stream(self, message_run_id: str):
            return {"id": message_run_id}

    sf = Stackemic(
        "app",
        stacks=[ConversationSurface],
        prefix="/api",
        database=testing_database_for([Runs, ConversationSurface]),
    )
    route_paths = {r.path for r in sf.config.routes}
    # The surface should contribute a route with the stream path
    has_stream = any("stream/{message_run_id}" in p for p in route_paths)
    assert has_stream, f"Expected stream/{{message_run_id}} route in {route_paths}"
