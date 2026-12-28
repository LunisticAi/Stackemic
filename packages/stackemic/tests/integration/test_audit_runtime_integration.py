"""Integration tests for runtime audit access through endpoint context."""

from __future__ import annotations

import pytest

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import PATCH, POST, BaseModel, Stack
from stackemic.runtime.serve.context_services.audit import AuditAction

from ._helpers import make_public_app

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


class AuditRuntimeItem(BaseModel):
    __tablename__ = "audit_runtime_items"

    id: int
    status: str

    @POST("create", audit=True)
    def create(self, status) -> dict[str, object]:
        self.audit.log_create("item-1", status=status)
        return {
            "status": status,
            "same_instance": self.audit is self.audit.current(),
            "audit_id": id(self.audit),
        }

    @PATCH("update/{id}")
    def update(self, id, status) -> dict[str, object]:
        self.audit.log_update(
            id,
            changes={"status": {"new": status}},
        )
        return {"id": id, "status": status}


def test_audit_emit_with_inferred_table_name():
    api = make_public_app("helpdesk", stacks=[Stack(AuditRuntimeItem)], prefix="/api")
    api.audit.clear_entries()
    client = TestClient(api.app)

    response = client.post("/api/audit_runtime_items/create", json={"status": "draft"})

    assert response.status_code == 201
    assert response.json()["same_instance"] is True
    assert response.json()["audit_id"] == id(api.audit)

    entries = api.audit.get_entries()
    assert len(entries) == 1
    assert entries[0].action == AuditAction.CREATE
    assert entries[0].table_name == "audit_runtime_items"
    assert entries[0].record_id == "item-1"
    assert entries[0].extra["status"] == "draft"


def test_audit_update_from_endpoint():
    api = make_public_app("helpdesk", stacks=[Stack(AuditRuntimeItem)], prefix="/api")
    api.audit.clear_entries()
    client = TestClient(api.app)

    response = client.patch(
        "/api/audit_runtime_items/update/42",
        json={"status": "published"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 42, "status": "published"}

    entries = api.audit.get_entries()
    assert len(entries) == 1
    assert entries[0].action == AuditAction.UPDATE
    assert entries[0].table_name == "audit_runtime_items"
    assert entries[0].record_id == 42
    assert entries[0].changes == {"status": {"new": "published"}}


def test_audit_not_exposed_in_route_type_info():
    api = make_public_app("audit-type-info", stacks=[Stack(AuditRuntimeItem)], prefix="/api")
    route = next(
        route
        for route in api.config.routes
        if route.owner == "AuditRuntimeItem" and route.method_name == "create"
    )

    assert "audit" not in route.type_info.parameters


def test_http_payload_named_audit_is_treated_as_normal_input():
    class AuditPayloadItem(BaseModel):
        __tablename__ = "audit_payload_items"

        id: int

        @POST("create")
        def create(self, status: str, audit: str) -> dict[str, str]:
            self.audit.log_create("item-1", payload_audit=audit)
            return {"status": status, "audit": audit}

    api = make_public_app("audit-payload", stacks=[Stack(AuditPayloadItem)], prefix="/api")
    api.audit.clear_entries()
    client = TestClient(api.app)
    response = client.post(
        "/api/audit_payload_items/create",
        json={"status": "draft", "audit": "client-value"},
    )

    assert response.status_code == 201
    assert response.json() == {"status": "draft", "audit": "client-value"}
    entries = api.audit.get_entries()
    assert len(entries) == 1
    assert entries[0].extra["payload_audit"] == "client-value"
