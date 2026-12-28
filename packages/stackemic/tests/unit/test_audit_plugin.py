"""Tests for audit runtime behavior."""

from __future__ import annotations

import pytest
from stackemic.runtime.serve.context_services.audit import (
    AuditAction,
    AuditAPI,
    AuditContext,
    AuditEntry,
    clear_audit_context,
    clear_current_audit_api,
    set_audit_context,
    set_current_audit_api,
)


@pytest.fixture(autouse=True)
def _isolate_audit_bindings():
    clear_current_audit_api()
    clear_audit_context()
    yield
    clear_current_audit_api()
    clear_audit_context()


class TestAuditEntryTypes:
    def test_audit_action_values(self):
        assert AuditAction.CREATE.value == "create"
        assert AuditAction.UPDATE.value == "update"
        assert AuditAction.DELETE.value == "delete"

    def test_audit_entry_to_dict(self):
        entry = AuditEntry(
            action=AuditAction.DELETE,
            table_name="orders",
            record_id=42,
            user_id="admin",
        )

        payload = entry.to_dict()
        assert payload["action"] == "delete"
        assert payload["table_name"] == "orders"
        assert payload["record_id"] == "42"
        assert payload["user_id"] == "admin"
        assert "timestamp" in payload


class TestAuditPlugin:
    def setup_method(self):
        AuditAPI.clear_entries()
        AuditAPI.configure(handler=None, user_resolver=None, enabled=True)
        clear_current_audit_api()
        clear_audit_context()

    def test_log_helpers(self):
        audit = AuditAPI()
        audit.log_create("users", 1)
        audit.log_update("users", 1, changes={"name": ("a", "b")})
        audit.log_delete("users", 1)

        entries = AuditAPI.get_entries()
        assert len(entries) == 3
        assert [entry.action for entry in entries] == [
            AuditAction.CREATE,
            AuditAction.UPDATE,
            AuditAction.DELETE,
        ]

    def test_user_resolver_is_applied(self):
        audit = AuditAPI()
        AuditAPI.configure(user_resolver=lambda: "user-1")
        audit.log_create("tasks", 10)
        entries = AuditAPI.get_entries()
        assert len(entries) == 1
        assert entries[0].user_id == "user-1"

    def test_handler_bypasses_in_memory_store(self):
        audit = AuditAPI()
        captured: list[AuditEntry] = []
        AuditAPI.configure(handler=captured.append)
        audit.log_create("tasks", 10)
        assert len(captured) == 1
        assert len(AuditAPI.get_entries()) == 0

    def test_disabled_mode_skips_logging(self):
        audit = AuditAPI()
        AuditAPI.configure(enabled=False)
        audit.log_create("tasks", 1)
        assert AuditAPI.get_entries() == []

    def test_get_entries_filters(self):
        audit = AuditAPI()
        audit.log_create("users", 1)
        audit.log_update("users", 1)
        audit.log_create("orders", 2)

        users = AuditAPI.get_entries(table_name="users")
        assert len(users) == 2

        only_updates = AuditAPI.get_entries(action=AuditAction.UPDATE)
        assert len(only_updates) == 1
        assert only_updates[0].action == AuditAction.UPDATE

        limited = AuditAPI.get_entries(limit=1)
        assert len(limited) == 1
        assert limited[0].table_name == "orders"


class TestAuditAPI:
    def setup_method(self):
        AuditAPI.clear_entries()
        AuditAPI.configure(handler=None, user_resolver=None, enabled=True)
        clear_current_audit_api()
        clear_audit_context()

    def test_requires_context_or_explicit_table(self):
        audit = AuditAPI()
        with pytest.raises(RuntimeError, match="Cannot infer table name"):
            audit.log_create("record-1")

    def test_supports_explicit_table_without_context(self):
        audit = AuditAPI()
        audit.log_create("orders", "record-1", status="draft")

        entries = AuditAPI.get_entries()
        assert len(entries) == 1
        assert entries[0].table_name == "orders"
        assert entries[0].record_id == "record-1"
        assert entries[0].extra["status"] == "draft"

    def test_infers_table_from_request_context(self):
        audit = AuditAPI()
        context = AuditContext(
            stack="app",
            owner="Order",
            table_name="orders",
            endpoint="create",
            path="/orders/create",
            http_method="POST",
        )
        set_current_audit_api(audit)
        set_audit_context(context)

        audit.log_update("record-1", changes={"status": {"new": "published"}})

        entries = AuditAPI.get_entries()
        assert len(entries) == 1
        assert entries[0].table_name == "orders"
        assert entries[0].record_id == "record-1"
        assert entries[0].changes == {"status": {"new": "published"}}

    def test_persists_application_and_activation_identity_from_context(self):
        audit = AuditAPI()
        activation = {
            "project_key": "project-main",
            "application_id": "billing",
            "scope": "tenant",
            "scope_value": "tenant-a",
            "service": "worker",
        }
        set_current_audit_api(audit)
        set_audit_context(
            AuditContext(
                stack="app",
                owner="Order",
                table_name="orders",
                endpoint="create",
                path="/orders/create",
                http_method="POST",
                application_id="billing",
                project_key="project-main",
                activation_identities=(activation,),
            )
        )

        audit.log_create("record-1")

        entry = AuditAPI.get_entries()[0]
        assert entry.extra["application_id"] == "billing"
        assert entry.extra["project_key"] == "project-main"
        assert entry.extra["activation_identities"] == [activation]


def test_the_memory_store_keeps_the_newest_entries(monkeypatch):
    from stackemic.runtime.serve.context_services.audit import AUDIT_MEMORY_LIMIT

    monkeypatch.setattr(AuditAPI, "_handler", None)
    monkeypatch.setattr(AuditAPI, "_enabled", True)
    AuditAPI.clear_entries()
    try:
        total = AUDIT_MEMORY_LIMIT + 5
        for index in range(total):
            AuditAPI._append(
                AuditEntry(action=AuditAction.CREATE, table_name="orders", record_id=index)
            )

        entries = AuditAPI.get_entries()

        assert isinstance(entries, list)
        assert len(entries) == AUDIT_MEMORY_LIMIT
        assert entries[0].record_id == total - AUDIT_MEMORY_LIMIT
        assert entries[-1].record_id == total - 1
    finally:
        AuditAPI.clear_entries()
