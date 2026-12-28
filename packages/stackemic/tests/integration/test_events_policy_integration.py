from __future__ import annotations

from typing import Any

from stackemic import GET, POST, BaseModel, Stack
from stackemic.core.contracts.config import RouteSpec
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app


class EventPolicyItem(Stack(BaseModel)):
    __tablename__ = "event_policy_items"

    name: str

    @GET("")
    def list(self) -> list[dict[str, Any]]:
        return [{"id": 1, "status": "done"}]

    @POST("")
    def create(self, name) -> dict[str, Any]:
        return {"id": 2, "name": name}

    @GET("fail")
    def fail(self) -> None:
        raise ValueError("intentional error")


def test_events_policy_receives_pre_post_and_error_phases() -> None:
    events: list[tuple[str, str, Any]] = []

    def track(phase: str, spec: RouteSpec, data: Any) -> None:
        events.append((phase, spec.method_name, data))

    app = make_public_app(
        "events-policy",
        stacks=[EventPolicyItem],
        prefix="/api",
        events_policy=track,
    )
    with TestClient(app.app, raise_server_exceptions=False) as client:
        response = client.get("/api/event_policy_items")
        assert response.status_code == 200
        assert [phase for phase, _, _ in events] == ["pre", "post"]
        assert events[-1][2] == [{"id": 1, "status": "done"}]

        events.clear()
        response = client.get("/api/event_policy_items/fail")
        assert response.status_code == 500
        assert [phase for phase, _, _ in events] == ["pre", "error"]
