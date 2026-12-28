"""Model metadata refresh must preserve SQLAlchemy instrumentation and writes."""

from __future__ import annotations

from datetime import datetime
from typing import get_type_hints

import pytest
from sqlalchemy import inspect
from sqlalchemy.orm.attributes import InstrumentedAttribute
from stackemic import BaseModel, Stack, Stackemic
from stackemic.core.models.orm import map_model
from stackemic.databases import SQLite
from stackemic.plugins.caching import Cache, InMemoryCache
from stackemic.plugins.sdk import ModelAugmentation, PluginContribution
from stackemic.plugins.soft_delete import SoftDelete
from stackemic.plugins.timestamps import Timestamps
from stackemic.schema import Column, ForeignKey, String, relationship
from stackemic.tooling.testing.helpers import testing_database_for


def test_explicit_primary_key_and_column_options_survive_metadata_refresh():
    class CompositeRecord(BaseModel):
        __tablename__ = "orm_tracking_explicit_primary_key"
        namespace: str = Column(String(64), primary_key=True)
        external_id: str = Column(String(64), primary_key=True)
        name: str = Column(String(128), nullable=False, default="Draft")

    mapper = inspect(CompositeRecord)
    descriptors = {name: getattr(CompositeRecord, name) for name in mapper.columns.keys()}
    CompositeRecord._ensure_orm_mapping(force=True)
    assert "id" not in CompositeRecord.__table__.columns
    assert inspect(CompositeRecord) is mapper
    assert all(getattr(CompositeRecord, name) is value for name, value in descriptors.items())
    assert CompositeRecord.__table__.c.name.type.length == 128
    assert CompositeRecord.__table__.c.name.default.arg == "Draft"
    runtime = testing_database_for([CompositeRecord]).build()
    try:
        with runtime.session_local() as session:
            session.add(CompositeRecord(namespace="tenant", external_id="row"))
            session.commit()
        with runtime.session_local() as session:
            row = session.get(CompositeRecord, ("tenant", "row"))
            assert row.name == "Draft"
            row.name = "Published"
            session.commit()
        with runtime.session_local() as session:
            assert session.get(CompositeRecord, ("tenant", "row")).name == "Published"
    finally:
        runtime.engine.dispose()


def test_relationships_and_sibling_writes_survive_schema_extension_and_rejected_removal():
    class TrackingParentRecord(BaseModel):
        __tablename__ = "orm_tracking_relationship_parent"
        name: str
        children = relationship("TrackingChildRecord", back_populates="parent")

    class TrackingChildRecord(BaseModel):
        __tablename__ = "orm_tracking_relationship_child"
        name: str
        parent_id: str = Column(ForeignKey("orm_tracking_relationship_parent.id"))
        parent = relationship(TrackingParentRecord, back_populates="children")

    api = Stackemic(
        "tracking-relationships",
        stacks=[Stack(TrackingParentRecord), Stack(TrackingChildRecord)],
        database=SQLite(":memory:"),
        plugins=[SoftDelete(), Timestamps()],
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    try:
        descriptors = {
            name: getattr(TrackingParentRecord, name)
            for name in inspect(TrackingParentRecord).attrs.keys()
        }
        with pytest.raises(RuntimeError, match="missing removal of relationship declarations"):
            map_model(
                TrackingParentRecord,
                annotations=get_type_hints(TrackingParentRecord),
                relationships={},
                enums={},
                augment_existing=True,
            )
        assert all(
            getattr(TrackingParentRecord, name) is value for name, value in descriptors.items()
        )
        runtime = testing_database_for([TrackingParentRecord, TrackingChildRecord]).build()
        with runtime.session_local() as session:
            parent = TrackingParentRecord(id="parent", name="Draft")
            parent.children.append(TrackingChildRecord(id="child", name="Draft"))
            session.add(parent)
            session.commit()
        with runtime.session_local() as session:
            parent = session.get(TrackingParentRecord, "parent")
            parent.name = "Published"
            parent.children[0].name = "Published child"
            parent.children[0].soft_delete()
            session.commit()
        with runtime.session_local() as session:
            parent = session.get(TrackingParentRecord, "parent")
            assert parent.name == "Published"
            assert parent.children[0].name == "Published child"
            assert parent.children[0].is_deleted
            assert parent.children[0].parent is parent
    finally:
        api.database_runtime.engine.dispose()


class Marker:
    name = "tracking-marker"

    def build(self, _context):
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name=self.name, apply=lambda model: model),)
        )


def _record(shape: str, suffix: str):
    base = BaseModel if shape == "model" else Stack(BaseModel)

    class Record(base):
        __tablename__ = f"orm_tracking_{shape}_{suffix}"
        id: int
        name: str

    return Record


def _application(record, shape: str, plugins):
    return Stackemic(
        f"tracking-{record.__tablename__}",
        stacks=[Stack(record) if shape == "model" else record],
        database=SQLite(":memory:"),
        plugins=plugins,
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
    )


def _persist_changes(runtime, record, *, soft_delete: bool = False) -> None:
    with runtime.session_local() as session:
        session.add(record(id=1, name="Draft"))
        session.commit()
    with runtime.session_local() as session:
        row = session.get(record, 1)
        assert row is not None
        row.name = "Published"
        row.updated_at = datetime(2030, 1, 1)
        if soft_delete:
            row.soft_delete()
        assert inspect(row).attrs.name.history.has_changes()
        assert inspect(row).attrs.updated_at.history.has_changes()
        session.commit()
    with runtime.session_local() as session:
        row = session.get(record, 1)
        assert row is not None
        assert row.name == "Published"
        assert row.updated_at == datetime(2030, 1, 1)
        if soft_delete:
            assert row.is_deleted


@pytest.mark.parametrize("shape", ("model", "stack"))
@pytest.mark.parametrize("plugin_name", ("timestamps", "cache", "marker"))
def test_no_schema_change_plugin_preserves_descriptors_and_writes(shape, plugin_name):
    record = _record(shape, plugin_name)
    descriptors = {name: getattr(record, name) for name in inspect(record).columns.keys()}
    mapper = inspect(record)
    plugin = {
        "timestamps": Timestamps(),
        "cache": Cache(backend=InMemoryCache()),
        "marker": Marker(),
    }[plugin_name]
    api = _application(record, shape, [plugin])
    runtime = testing_database_for([record]).build()
    try:
        assert inspect(record) is mapper
        for name, descriptor in descriptors.items():
            assert getattr(record, name) is descriptor
            assert isinstance(descriptor, InstrumentedAttribute)
        _persist_changes(runtime, record)
    finally:
        runtime.engine.dispose()
        api.database_runtime.engine.dispose()


@pytest.mark.parametrize("shape", ("model", "stack"))
def test_repeated_unchanged_mapping_preserves_instrumentation(shape):
    record = _record(shape, "repeated")
    mapper = inspect(record)
    descriptors = {name: getattr(record, name) for name in mapper.columns.keys()}
    columns = tuple(record.__table__.columns)
    for _ in range(3):
        map_model(
            record,
            annotations=get_type_hints(record),
            relationships={},
            enums={},
            augment_existing=True,
        )
        assert inspect(record) is mapper
        assert tuple(record.__table__.columns) == columns
        assert all(getattr(record, name) is value for name, value in descriptors.items())
    runtime = testing_database_for([record]).build()
    try:
        _persist_changes(runtime, record)
    finally:
        runtime.engine.dispose()


@pytest.mark.parametrize("shape", ("model", "stack"))
def test_rejected_column_removal_does_not_destroy_existing_descriptors(shape):
    record = _record(shape, "rejected_removal")
    mapper = inspect(record)
    descriptors = {name: getattr(record, name) for name in mapper.columns.keys()}
    annotations = get_type_hints(record)
    annotations.pop("name")
    with pytest.raises(RuntimeError, match="missing removal of mapped columns: name"):
        map_model(
            record,
            annotations=annotations,
            relationships={},
            enums={},
            augment_existing=True,
        )
    assert inspect(record) is mapper
    assert all(getattr(record, name) is value for name, value in descriptors.items())
    runtime = testing_database_for([record]).build()
    try:
        _persist_changes(runtime, record)
    finally:
        runtime.engine.dispose()


@pytest.mark.parametrize("shape", ("model", "stack"))
@pytest.mark.parametrize("timestamp_first", (True, False))
def test_added_column_remaps_existing_fields_and_preserves_later_refresh(shape, timestamp_first):
    record = _record(shape, f"added_{timestamp_first}")
    plugins = [Timestamps(), SoftDelete()] if timestamp_first else [SoftDelete(), Timestamps()]
    api = _application(record, shape, plugins)
    runtime = testing_database_for([record]).build()
    try:
        assert "deleted_at" in record.__table__.columns
        assert all(
            isinstance(getattr(record, name), InstrumentedAttribute)
            for name in inspect(record).columns.keys()
        )
        _persist_changes(runtime, record, soft_delete=True)
    finally:
        runtime.engine.dispose()
        api.database_runtime.engine.dispose()
