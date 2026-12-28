"""Tests for soft-delete model plugin behavior."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session as SASession
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.soft_delete import SoftDelete


class TestSoftDelete:
    def test_global_model_plugins_apply_to_model(self):
        class SoftDeleteModelGlobal(BaseModel):
            __tablename__ = "soft_delete_plugin_global_model"
            id: int
            title: str

        Stackemic(
            "soft-delete-model-global",
            stacks=[Stack(SoftDeleteModelGlobal)],
            plugins=[SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        instance = SoftDeleteModelGlobal()
        instance.deleted_at = None

        assert hasattr(SoftDeleteModelGlobal, "deleted_at")
        assert hasattr(SoftDeleteModelGlobal, "_soft_delete_plugin")
        assert SoftDeleteModelGlobal._soft_delete_plugin is True
        assert "deleted_at" in SoftDeleteModelGlobal.__table__.c

        assert instance.is_deleted is False
        instance.soft_delete()
        assert isinstance(instance.deleted_at, datetime)
        assert instance.is_deleted is True
        instance.restore()
        assert instance.deleted_at is None
        assert instance.is_deleted is False

    def test_model_plugin_declaration_adds_fields_and_helpers(self):
        class SoftDeleteModel(BaseModel):
            __tablename__ = "soft_delete_plugin_model"
            id: int
            title: str

        Stackemic(
            "soft-delete-model",
            stacks=[Stack(SoftDeleteModel)],
            plugins=[SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        instance = SoftDeleteModel()
        instance.deleted_at = None

        assert hasattr(SoftDeleteModel, "deleted_at")
        assert hasattr(SoftDeleteModel, "_soft_delete_plugin")
        assert SoftDeleteModel._soft_delete_plugin is True
        assert SoftDelete.get_soft_delete_column() == "deleted_at"
        assert "deleted_at" in SoftDeleteModel.__table__.c
        assert {"soft_delete", "restore"} <= set(SoftDeleteModel.get_private_methods())

        assert instance.is_deleted is False
        instance.soft_delete()
        assert isinstance(instance.deleted_at, datetime)
        assert instance.is_deleted is True
        instance.restore()
        assert instance.deleted_at is None
        assert instance.is_deleted is False

    def test_query_helpers_keep_existing_behavior(self):
        class MockQuery:
            pass

        query = MockQuery()
        assert SoftDelete.filter_active(query) is query
        assert SoftDelete.include_deleted(query) is query
        assert SoftDelete.only_deleted(query) is query

    def test_filter_active_with_real_sqlite(self):
        class SoftDeleteItem(BaseModel):
            __tablename__ = "soft_delete_real_filter"
            id: int
            title: str

        Stackemic(
            "soft-delete-real-filter",
            stacks=[Stack(SoftDeleteItem)],
            plugins=[SoftDelete()],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )

        engine = create_engine("sqlite:///:memory:")
        SoftDeleteItem.__table__.create(engine, checkfirst=True)

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with SASession(engine) as session:
            active_row = SoftDeleteItem(id=1, title="active", deleted_at=None)
            deleted_row = SoftDeleteItem(id=2, title="deleted", deleted_at=now)
            session.add(active_row)
            session.add(deleted_row)
            session.commit()

        with SASession(engine) as session:
            query = session.query(SoftDeleteItem)
            filtered = SoftDelete.filter_active(query)
            results = filtered.all()
            assert len(results) == 1
            assert results[0].id == 1
            assert results[0].title == "active"

            deleted_query = SoftDelete.only_deleted(session.query(SoftDeleteItem))
            deleted_results = deleted_query.all()
            assert len(deleted_results) == 1
            assert deleted_results[0].id == 2
            assert deleted_results[0].title == "deleted"

            all_results = SoftDelete.include_deleted(session.query(SoftDeleteItem)).all()
            assert len(all_results) == 2
