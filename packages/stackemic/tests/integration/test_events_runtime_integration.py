"""Integration tests for runtime events access through endpoint context."""

from __future__ import annotations

import pytest

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import POST, BaseModel, Stack

from ._helpers import make_public_app

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


class EventRuntimeItem(Stack(BaseModel)):
    __tablename__ = "event_runtime_items"

    @POST("create", events=True)
    async def create(self, name):
        results = await self.events.emit({"name": name})
        return {
            "name": name,
            "handler_count": len(results),
            "same_instance": self.events is self.events.current(),
            "events_id": id(self.events),
        }

    @POST("named", events=True)
    async def named(self, name):
        await self.events.emit("order.created", {"name": name})
        return {"ok": True}

    @POST("sync")
    def sync(self, name):
        results = self.events.emit({"name": name})
        return {"handler_count": len(results)}


def test_events_emit_with_inferred_name():
    api = make_public_app("helpdesk", stacks=[EventRuntimeItem], prefix="/api")
    captured = []

    @api.events.on("helpdesk.event_runtime_item.create")
    def on_created(payload):
        captured.append(payload["name"])
        return "ok"

    client = TestClient(api.app)
    response = client.post("/api/event_runtime_items/create", json={"name": "joe"})

    assert response.status_code == 201
    assert response.json()["handler_count"] == 1
    assert response.json()["same_instance"] is True
    assert response.json()["events_id"] == id(api.events)
    assert captured == ["joe"]


def test_events_emit_with_explicit_name():
    api = make_public_app("helpdesk", stacks=[EventRuntimeItem], prefix="/api")
    captured = []

    @api.events.on("order.created")
    def on_created(payload):
        captured.append(payload["name"])

    client = TestClient(api.app)
    response = client.post("/api/event_runtime_items/named", json={"name": "mia"})

    assert response.status_code == 201
    assert response.json() == {"ok": True}
    assert captured == ["mia"]


def test_events_emit_from_sync_endpoint():
    api = make_public_app("helpdesk", stacks=[EventRuntimeItem], prefix="/api")
    captured = []

    @api.events.on("helpdesk.event_runtime_item.sync")
    def on_created(payload):
        captured.append(payload["name"])
        return "ok"

    client = TestClient(api.app)
    response = client.post("/api/event_runtime_items/sync", json={"name": "zoe"})

    assert response.status_code == 201
    assert response.json() == {"handler_count": 1}
    assert captured == ["zoe"]


def test_events_not_exposed_in_route_type_info():
    api = make_public_app("events-type-info", stacks=[EventRuntimeItem], prefix="/api")
    route = next(
        route
        for route in api.config.routes
        if route.owner == "EventRuntimeItem" and route.method_name == "create"
    )

    assert "events" not in route.type_info.parameters


def test_http_payload_named_events_is_treated_as_normal_input():
    class EventsPayloadItem(Stack(BaseModel)):
        __tablename__ = "events_payload_items"

        @POST("create")
        def create(self, name, events):
            self.events.emit_now("custom.event", {"name": name, "payload_events": events})
            return {"ok": True}

    api = make_public_app("events-payload", stacks=[EventsPayloadItem], prefix="/api")
    captured = []

    @api.events.on("custom.event")
    def on_custom(payload):
        captured.append(payload)

    client = TestClient(api.app)
    response = client.post(
        "/api/events_payload_items/create",
        json={"name": "joe", "events": "client-value"},
    )

    assert response.status_code == 201
    assert response.json() == {"ok": True}
    assert captured == [{"name": "joe", "payload_events": "client-value"}]
