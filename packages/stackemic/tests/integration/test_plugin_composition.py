"""Integration tests for model plugin composition."""

from __future__ import annotations

import warnings
from datetime import datetime

from sqlalchemy.exc import SADeprecationWarning, SAWarning
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.soft_delete import SoftDelete
from stackemic.plugins.timestamps import Timestamps
from stackemic.runtime.serve.context_services.audit import AuditAction, AuditAPI


class TestModelPluginComposition:
    def setup_method(self):
        AuditAPI.clear_entries()
        AuditAPI.configure(handler=None, user_resolver=None, enabled=True)

    def test_full_model_plugin_set_adds_all_fields(self):
        class FullModel(BaseModel):
            __tablename__ = "plugin_composed_full_models"
            name: str

        Stackemic(
            "plugin-composition-full",
            stacks=[Stack(FullModel)],
            plugins=[Timestamps(), SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        row = FullModel()
        row.deleted_at = None

        assert "created_at" in FullModel.__table__.c
        assert "updated_at" in FullModel.__table__.c
        assert "deleted_at" in FullModel.__table__.c

        assert FullModel._timestamps_plugin is True
        assert FullModel._soft_delete_plugin is True

        assert row.is_deleted is False
        row.soft_delete()
        assert isinstance(row.deleted_at, datetime)
        assert row.is_deleted is True
        row.restore()
        assert row.deleted_at is None
        assert row.is_deleted is False

    def test_plugin_order_does_not_break_composition(self):
        class ModelA(BaseModel):
            __tablename__ = "plugin_order_model_a"
            name: str

        Stackemic(
            "plugin-composition-order-a",
            stacks=[Stack(ModelA)],
            plugins=[Timestamps(), SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        class ModelB(BaseModel):
            __tablename__ = "plugin_order_model_b"
            name: str

        Stackemic(
            "plugin-composition-order-b",
            stacks=[Stack(ModelB)],
            plugins=[SoftDelete(), Timestamps()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        for model_cls in (ModelA, ModelB):
            assert "created_at" in model_cls.__table__.c
            assert "deleted_at" in model_cls.__table__.c

    def test_audit_logging_with_soft_delete_flow(self):
        class Document(BaseModel):
            __tablename__ = "plugin_audit_documents"
            title: str

        Stackemic(
            "plugin-composition-doc",
            stacks=[Stack(Document)],
            plugins=[SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        doc = Document()
        doc.id = 42
        doc.deleted_at = None

        audit = AuditAPI()
        AuditAPI.configure(user_resolver=lambda: "user-123")
        audit.log_create("plugin_audit_documents", doc.id)

        doc.soft_delete()
        audit.log_update(
            "plugin_audit_documents",
            doc.id,
            changes={"deleted_at": (None, doc.deleted_at)},
        )

        old_deleted_at = doc.deleted_at
        doc.restore()
        audit.log_update(
            "plugin_audit_documents",
            doc.id,
            changes={"deleted_at": (old_deleted_at, None)},
        )
        audit.log_delete("plugin_audit_documents", doc.id)

        entries = AuditAPI.get_entries()
        assert len(entries) == 4
        assert [entry.action for entry in entries] == [
            AuditAction.CREATE,
            AuditAction.UPDATE,
            AuditAction.UPDATE,
            AuditAction.DELETE,
        ]
        assert all(entry.user_id == "user-123" for entry in entries)

    def test_unified_plugins_surface_applies_model_plugins_globally(self):
        class GlobalPluginModel(BaseModel):
            __tablename__ = "plugin_global_plugins_surface"
            name: str

        Stackemic(
            "plugin-composition-global-surface",
            stacks=[Stack(GlobalPluginModel)],
            plugins=[Timestamps()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        assert "created_at" in GlobalPluginModel.__table__.c
        assert "updated_at" in GlobalPluginModel.__table__.c

    def test_stack_scoped_plugins_apply_only_to_stack_models(self):
        class ScopedA(BaseModel):
            __tablename__ = "scoped_a"
            name: str

        class ScopedB(BaseModel):
            __tablename__ = "scoped_b"
            name: str

        stack_a = Stack(ScopedA, plugins=[Timestamps()])
        stack_b = Stack(ScopedB)
        Stackemic(
            "plugin-composition-stack-scope",
            stacks=[stack_a, stack_b],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        stack_a_spec = list(stack_a.get_config().stacks.values())[0]
        stack_b_spec = list(stack_b.get_config().stacks.values())[0]
        assert "timestamps" in stack_a_spec.plugins
        assert "timestamps" not in stack_b_spec.plugins

    def test_positional_stack_plugin_matches_plugins_keyword(self):
        class PositionalModel(BaseModel):
            __tablename__ = "stack_positional_model"
            name: str

        stack_positional = Stack(PositionalModel, Timestamps())
        Stackemic(
            "plugin-composition-stack-positional",
            stacks=[stack_positional],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        stack_spec = list(stack_positional.get_config().stacks.values())[0]
        assert "timestamps" in stack_spec.plugins

    def test_plugin_augment_without_sadeprecation(self):
        class NoWarningModel(BaseModel):
            __tablename__ = "plugin_no_sadeprecation_models"

            name: str

        Stackemic(
            "plugin-no-sadeprecation",
            stacks=[Stack(NoWarningModel)],
            plugins=[Timestamps(), SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always", category=SADeprecationWarning)
            NoWarningModel._ensure_orm_mapping(force=True)

        assert not any(item.category is SADeprecationWarning for item in captured), [
            item.message for item in captured
        ]

    def test_plugin_composition_mapping_is_sawarning_free(self):
        class WarningSafeModel(BaseModel):
            __tablename__ = "plugin_composition_no_sawarning_model"
            name: str

        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always", category=SAWarning)
            Stackemic(
                "plugin-composition-no-sawarning",
                stacks=[Stack(WarningSafeModel)],
                plugins=[SoftDelete(), Timestamps()],
                database=SQLite(),
                mode="dev",
                schema_management={"mode": "bootstrap"},
            )

        assert not any(item.category is SAWarning for item in captured), [
            str(item.message) for item in captured if item.category is SAWarning
        ]
