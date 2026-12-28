from __future__ import annotations

import enum
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.core.schema.field_metadata import model_field_contracts, normalize_field_default
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient


class PlainDefaultRecord(BaseModel):
    __tablename__ = "plain_default_records"
    __enums__ = {"status": ["draft", "published"]}

    name: str
    flag: bool = False
    enabled: bool = True
    count: int = 3
    ratio: float = 0.5
    label: str = ""
    status: str = "draft"
    note: Optional[str] = None
    hint: str | None = "fallback"


class PlainDefaultStack(Stack(PlainDefaultRecord)):
    @POST
    def create(self, name: str) -> dict[str, Any]:
        record = PlainDefaultRecord(name=name)
        Session.add(record)
        Session.flush()
        return {"id": record.id}

    @GET
    def read(self, id: str) -> dict[str, Any]:
        record = Session.get(PlainDefaultRecord, id)
        assert record is not None
        return {
            "flag": record.flag,
            "enabled": record.enabled,
            "count": record.count,
            "ratio": record.ratio,
            "label": record.label,
            "status": record.status,
            "note": record.note,
            "hint": record.hint,
        }


def _runtime(tmp_path: Path, *stacks: type) -> Stackemic:
    app = Stackemic(
        "plain-defaults",
        stacks=list(stacks),
        database=SQLite(str(tmp_path / "plain-defaults.db")),
        mode="dev",
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    return app


def test_plain_annotation_default_is_the_column_insert_default() -> None:
    columns = PlainDefaultRecord.__table__.c

    assert columns.flag.default.arg is False
    assert columns.enabled.default.arg is True
    assert columns.count.default.arg == 3
    assert columns.ratio.default.arg == 0.5
    assert columns.label.default.arg == ""
    assert columns.status.default.arg == "draft"
    assert columns.flag.nullable is False
    assert columns.hint.nullable is True
    assert columns.hint.default.arg == "fallback"


def test_plain_annotation_default_never_reaches_ddl() -> None:
    for column in PlainDefaultRecord.__table__.c:
        assert column.server_default is None, column.name


def test_optional_none_default_stays_nullable_without_default() -> None:
    note = PlainDefaultRecord.__table__.c.note

    assert note.nullable is True
    assert note.default is None


def test_plain_annotation_default_applies_on_construction() -> None:
    record = PlainDefaultRecord(name="a")

    assert record.flag is False
    assert record.enabled is True
    assert record.count == 3
    assert record.label == ""
    assert record.status == "draft"
    assert record.note is None
    assert record.hint == "fallback"


def test_explicit_constructor_values_override_plain_defaults() -> None:
    record = PlainDefaultRecord(name="a", flag=True, label="set", hint=None)

    assert record.flag is True
    assert record.label == "set"
    assert record.hint is None


def test_plain_annotation_default_is_persisted_when_field_is_omitted(tmp_path: Path) -> None:
    api = _runtime(tmp_path, PlainDefaultStack)

    with LifespanTestClient(api.app) as client:
        created = client.post("/plain_default_records/create", json={"name": "a"})
        assert created.status_code == 201, created.text
        read = client.get("/plain_default_records/read", params={"id": created.json()["id"]})

    assert read.status_code == 200, read.text
    assert read.json() == {
        "flag": False,
        "enabled": True,
        "count": 3,
        "ratio": 0.5,
        "label": "",
        "status": "draft",
        "note": None,
        "hint": "fallback",
    }


def test_plain_annotation_default_marks_field_optional_in_contracts() -> None:
    fields = PlainDefaultRecord.__fields__
    spec = {field.name: field for field in PlainDefaultRecord.get_model_spec().fields}
    contracts = model_field_contracts(PlainDefaultRecord)

    assert fields["flag"]["has_default"] is True
    assert fields["flag"]["default"] is False
    assert fields["label"]["default"] == ""
    assert spec["flag"].required is False
    assert spec["flag"].default is False
    assert spec["label"].required is False
    assert spec["name"].required is True
    assert contracts["flag"].has_default is True
    assert fields["note"]["has_default"] is False


@pytest.mark.parametrize("value", [[], {}, set(), bytearray(b"x")])
def test_mutable_plain_default_is_rejected_at_class_definition(value: object) -> None:
    with pytest.raises(TypeError, match="mutable default"):
        type(
            "MutableDefaultRecord",
            (BaseModel,),
            {
                "__tablename__": "mutable_default_records",
                "__annotations__": {"tags": type(value)},
                "tags": value,
            },
        )


class _Tier(enum.Enum):
    FREE = "free"


@pytest.mark.parametrize("value", [Decimal("1.25"), date(2026, 1, 1), _Tier.FREE, b"x", (1,)])
def test_non_json_plain_default_is_rejected_at_class_definition(value: object) -> None:
    with pytest.raises(TypeError, match="must be bool, int, float, or str"):
        type(
            "NonJsonDefaultRecord",
            (BaseModel,),
            {
                "__tablename__": "non_json_default_records",
                "__annotations__": {"value": type(value)},
                "value": value,
            },
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [(False, (True, False)), (0, (True, 0)), ("", (True, "")), (None, (False, None))],
)
def test_normalize_field_default_reads_plain_values(
    value: object, expected: tuple[bool, object]
) -> None:
    assert normalize_field_default(value, field_name="value") == expected


def test_plain_defaults_survive_registry_remap_by_schema_extension() -> None:
    from stackemic.plugins.soft_delete import SoftDelete

    class RemapBystander(BaseModel):
        __tablename__ = "plain_default_remap_bystanders"
        flag: bool = False

    class RemapExtended(BaseModel):
        __tablename__ = "plain_default_remap_extended"
        label: str = "draft"

    api = Stackemic(
        "plain-default-remap",
        stacks=[Stack(RemapBystander), Stack(RemapExtended)],
        database=SQLite(":memory:"),
        plugins=[SoftDelete()],
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    try:
        assert "deleted_at" in RemapExtended.__table__.c
        assert RemapBystander().flag is False
        assert RemapExtended().label == "draft"
    finally:
        api.database_runtime.engine.dispose()


def test_subclass_inherits_plain_default_until_it_redeclares_the_column() -> None:
    from stackemic.schema import Boolean, Column

    class InheritedParent(BaseModel):
        __tablename__ = "plain_default_inherited_parents"
        flag: bool = False

    class InheritedChild(InheritedParent):
        __tablename__ = "plain_default_inherited_children"

    class OverridingChild(InheritedParent):
        __tablename__ = "plain_default_overriding_children"
        flag: bool = Column(Boolean, nullable=False, default=True)

    assert InheritedChild().flag is False
    assert InheritedChild.__table__.c.flag.default.arg is False
    assert OverridingChild().flag is None
    assert OverridingChild.__table__.c.flag.default.arg is True
