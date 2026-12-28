from __future__ import annotations

from pathlib import Path

from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_fields import check_field_declarations
from stackemic.tooling.analysis.source_index import index_source


def _analysis(source: str):
    source_index = index_source(Path("/tmp/fields.py"), source)
    return reconcile_source_metadata(source_index, None)


def test_model_field_without_annotation() -> None:
    source = """
from stackemic import Model

class User(Model):
    name = ""
"""
    diags = check_field_declarations(_analysis(source))
    codes = {d.code for d in diags}
    assert "STACKEMIC_FIELD_TYPE_REQUIRED" in codes


def test_annotated_model_field_has_no_missing_type_diagnostic() -> None:
    source = """
from stackemic import Model

class User(Model):
    name: str
"""
    diags = check_field_declarations(_analysis(source))
    assert not any(d.code == "STACKEMIC_FIELD_TYPE_REQUIRED" for d in diags)


def test_relationship_declarations_are_not_model_fields() -> None:
    source = """
from stackemic import BaseModel
from stackemic.schema import Mapped, relationship

class Parent(BaseModel):
    children: Mapped[list["Child"]] = relationship("Child")
    untyped_children = relationship("Child")
"""
    source_index = index_source(Path("/tmp/relationships.py"), source)
    diags = check_field_declarations(reconcile_source_metadata(source_index, None))

    assert [field.name for field in source_index.models[0].fields] == []
    assert not any(d.code == "STACKEMIC_FIELD_TYPE_REQUIRED" for d in diags)


def test_a_text_id_without_a_default_gets_advice() -> None:
    source = """
import uuid
from stackemic import BaseModel
from stackemic.schema import Mapped, String, mapped_column

class Bare(BaseModel):
    id: str

class Generated(BaseModel):
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: "x")

class Number(BaseModel):
    id: int

class Unique(BaseModel):
    id: uuid.UUID
"""
    found = [
        diagnostic
        for diagnostic in check_field_declarations(_analysis(source))
        if diagnostic.code == "STACKEMIC_ID_DEFAULT_RECOMMENDED"
    ]
    assert [(item.severity, item.range.start_line) for item in found] == [("info", 7)]
    assert "'Bare.id'" in found[0].message
