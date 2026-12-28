from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Optional

import pytest
from stackemic import BaseModel
from stackemic.core.contracts.config import FieldSpec
from stackemic.core.contracts.field_docs import (
    annotation_field_descriptions,
    column_description,
    declared_field_column,
    normalized_description,
)
from stackemic.core.contracts.typing import unwrap_optional_annotation
from stackemic.core.models import fields as model_fields
from stackemic.core.schema.endpoint import annotation_to_schema
from stackemic.core.schema.field_metadata import (
    FieldMetadata,
    extract_field_metadata,
    is_nullable_type,
    model_field_contracts,
    normalize_field_default,
)
from stackemic.core.stacks.config_builder import build_model_spec
from stackemic.runtime.codegen.artifacts.client_generation.export import openapi_build
from stackemic.schema import Column, Mapped, String, mapped_column


@dataclass
class _FieldStub:
    default: object | None = None
    default_factory: object | None = None


def test_is_nullable_type_optional() -> None:
    assert is_nullable_type(Optional[str]) is True


def test_is_nullable_type_pep604_union() -> None:
    assert is_nullable_type(str | None) is True


def test_is_nullable_type_non_nullable() -> None:
    assert is_nullable_type(str) is False


def test_optional_normalization_preserves_nested_container_nullability() -> None:
    assert unwrap_optional_annotation(Optional[list[str | None]]) == (
        list[str | None],
        True,
    )
    assert unwrap_optional_annotation(list[str | None]) == (list[str | None], False)


def test_field_extraction_uses_structural_optional_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Model:
        legacy: Optional[str]
        pep604: str | None
        annotated_optional: Annotated[str | None, "metadata"]
        optional_container: list[str | None] | None
        nested_nullable_values: list[str | None]

    Model.__annotations__ = {
        "legacy": Optional[str],
        "pep604": str | None,
        "annotated_optional": Annotated[str | None, "metadata"],
        "optional_container": list[str | None] | None,
        "nested_nullable_values": list[str | None],
    }
    monkeypatch.setattr(
        model_fields,
        "get_type_hints",
        lambda cls: cls.__annotations__,
    )
    fields = model_fields.extract_fields(Model)

    assert fields["legacy"].required is False
    assert fields["legacy"].type == "str"
    assert fields["pep604"].required is False
    assert fields["pep604"].type == "str"
    assert fields["annotated_optional"].required is False
    assert fields["annotated_optional"].type == "str"
    assert fields["optional_container"].required is False
    assert fields["optional_container"].type == "list[Union[str, NoneType]]"
    assert fields["nested_nullable_values"].required is True


def test_extract_field_metadata_with_default() -> None:
    metadata = extract_field_metadata(
        field_name="name",
        field_type=str,
        field_obj=_FieldStub(default="alice"),
        constraints={"min_length": 1},
    )
    assert metadata.has_default is True
    assert metadata.default == "alice"
    assert metadata.nullable is False


def test_extract_field_metadata_with_default_factory() -> None:
    factory = list
    metadata = extract_field_metadata(
        field_name="tags",
        field_type=list[str],
        field_obj=_FieldStub(default=None, default_factory=factory),
        constraints={},
    )
    assert metadata.has_default is True
    assert metadata.default is factory


def test_normalize_field_default_without_field() -> None:
    has_default, default = normalize_field_default(None, field_name="name")
    assert has_default is False
    assert default is None


@dataclass
class _DescribedMetadata:
    description: str


def test_normalized_description_trims_and_collapses_whitespace() -> None:
    assert normalized_description("  Filter   by state ") == "Filter by state"


def test_normalized_description_blank_and_non_string_values_are_absent() -> None:
    assert normalized_description("") is None
    assert normalized_description("   ") is None
    assert normalized_description(None) is None
    assert normalized_description(7) is None


def test_declared_field_column_supports_column_and_mapped_column() -> None:
    column = Column(String(50))
    mapped = mapped_column(String(50), doc="d")
    assert declared_field_column(column) is column
    assert declared_field_column(mapped) is mapped.column
    assert declared_field_column(None) is None
    assert declared_field_column(object()) is None


def test_column_description_prefers_doc_then_comment() -> None:
    assert column_description(Column(String(10), doc="Doc.", comment="Comment.")) == "Doc."
    assert column_description(Column(String(10), comment="Comment.")) == "Comment."
    assert column_description(Column(String(10), doc="   ", comment="Comment.")) == "Comment."
    assert column_description(Column(String(10))) is None
    assert column_description(None) is None


def test_annotation_field_descriptions_reads_supported_annotated_metadata() -> None:
    class AnnotatedHost:
        titled: Annotated[str, _DescribedMetadata("  Short   title. ")]
        blank: Annotated[str, _DescribedMetadata("   ")]
        plain: str

    described = annotation_field_descriptions(AnnotatedHost)

    assert described["titled"] == "Short title."
    assert "blank" not in described
    assert "plain" not in described


def test_field_metadata_description_defaults_to_absent() -> None:
    metadata = FieldMetadata(
        name="name",
        python_type=str,
        nullable=False,
        has_default=False,
        default=None,
        constraints={},
    )

    assert metadata.description is None


def test_extract_field_metadata_carries_description() -> None:
    metadata = extract_field_metadata(
        field_name="name",
        field_type=str,
        field_obj=_FieldStub(default="alice"),
        constraints={},
        description="Display name.",
    )

    assert metadata.description == "Display name."


def test_extract_fields_retains_description_from_declared_columns() -> None:
    class DocTask(BaseModel):
        __tablename__ = "field_docs_doc_tasks"

        title: Mapped[str] = mapped_column(String(200), doc="Short title identifying the task.")
        note: Mapped[str | None] = mapped_column(String(200), comment="Free-form note.")
        code: Mapped[str] = mapped_column(String(20))

    fields = DocTask.__fields__

    assert fields["title"]["description"] == "Short title identifying the task."
    assert fields["note"]["description"] == "Free-form note."
    assert fields["code"]["description"] is None


def test_model_field_contracts_prefers_doc_then_comment_after_mapping() -> None:
    class ContractTask(BaseModel):
        __tablename__ = "field_docs_contract_tasks"

        title: Mapped[str] = mapped_column(String(100), doc="Doc wins.", comment="Comment loses.")
        summary: Mapped[str | None] = mapped_column(String(100), doc="   ", comment="Comment only.")
        code: Mapped[str] = mapped_column(String(10))

    contracts = model_field_contracts(ContractTask)

    assert contracts["title"].description == "Doc wins."
    assert contracts["summary"].description == "Comment only."
    assert contracts["code"].description is None
    assert contracts["title"].python_type == Mapped[str]
    assert contracts["summary"].python_type == Mapped[str | None]


def test_field_descriptions_survive_inherited_and_copied_columns() -> None:
    class DocBase(BaseModel):
        __tablename__ = "field_docs_base_tasks"

        title: Mapped[str] = mapped_column(String(100), doc="Base doc.", comment="Base comment.")

    class DocChild(DocBase):
        __tablename__ = "field_docs_child_tasks"

        extra: Mapped[str] = mapped_column(String(50), doc="Child doc.")

    base_contracts = model_field_contracts(DocBase)
    child_contracts = model_field_contracts(DocChild)

    assert base_contracts["title"].description == "Base doc."
    assert child_contracts["title"].description == "Base doc."
    assert child_contracts["extra"].description == "Child doc."


def test_field_descriptions_follow_alias_keys_over_sql_names() -> None:
    class AliasTask(BaseModel):
        __tablename__ = "field_docs_alias_tasks"

        title: Mapped[str] = mapped_column("sql_title", String(100), doc="Aliased doc.")

    contracts = model_field_contracts(AliasTask)

    assert contracts["title"].description == "Aliased doc."
    assert AliasTask.__fields__["title"]["description"] == "Aliased doc."


def test_annotated_description_metadata_is_supported_fallback() -> None:
    class AnnotatedTask(BaseModel):
        __tablename__ = "field_docs_annotated_tasks"

        title: Annotated[str, _DescribedMetadata("From annotation metadata.")] = mapped_column(
            String(80)
        )
        both: Annotated[str, _DescribedMetadata("Annotation loses.")] = mapped_column(
            String(80), doc="Column wins."
        )

    fields = AnnotatedTask.__fields__
    contracts = model_field_contracts(AnnotatedTask)

    assert fields["title"]["description"] == "From annotation metadata."
    assert contracts["title"].description == "From annotation metadata."
    assert contracts["both"].description == "Column wins."
    assert contracts["title"].python_type is str


def test_field_spec_to_dict_serializes_description_only_when_present() -> None:
    described = FieldSpec(name="title", type="str", description="Short title.")
    plain = FieldSpec(name="code", type="str")

    assert described.to_dict()["description"] == "Short title."
    assert "description" not in plain.to_dict()


def test_build_model_spec_carries_canonical_field_descriptions() -> None:
    class GraphTask(BaseModel):
        __tablename__ = "field_docs_graph_tasks"

        title: Mapped[str] = mapped_column(String(100), doc="Doc wins.", comment="Comment loses.")
        note: Mapped[str | None] = mapped_column(String(100), comment="Comment only.")
        label: Annotated[str, _DescribedMetadata("From annotation.")] = mapped_column(String(50))
        code: Mapped[str] = mapped_column(String(20))

    spec = build_model_spec(GraphTask)
    fields = {field.name: field for field in spec.fields}

    assert fields["title"].description == "Doc wins."
    assert fields["note"].description == "Comment only."
    assert fields["label"].description == "From annotation."
    assert fields["code"].description is None
    # Descriptions change nothing else: described and undescribed twin fields
    # keep identical requiredness, type projection, and defaults.
    assert fields["title"].required == fields["code"].required
    assert fields["code"].required is True
    assert fields["note"].required is False  # Its annotation accepts None.
    # `str()` type projection is pre-existing behavior; descriptions do not alter it.
    assert fields["title"].type == fields["code"].type == "<class 'str'>"
    assert fields["title"].default is None
    assert fields["title"].constraints == {}


def test_model_spec_to_dict_serializes_descriptions_only_when_present() -> None:
    class GraphTask(BaseModel):
        __tablename__ = "field_docs_graph_serialization_tasks"

        title: Mapped[str] = mapped_column(String(100), doc="Short title identifying the task.")
        code: Mapped[str] = mapped_column(String(20))

    serialized = build_model_spec(GraphTask).to_dict()
    fields_by_name = {field["name"]: field for field in serialized["fields"]}

    assert fields_by_name["title"]["description"] == "Short title identifying the task."
    assert "description" not in fields_by_name["code"]


def test_extract_fields_carries_descriptions_without_reinspecting_columns() -> None:
    class Declared:
        title: Mapped[str] = mapped_column(String(100), doc="Doc wins.", comment="Comment loses.")
        note: Mapped[str | None] = mapped_column(String(100), comment="Comment only.")
        raw: Annotated[str, _DescribedMetadata("From annotation metadata.")] = Column(String(80))
        plain: Mapped[str] = mapped_column(String(40))

    fields = model_fields.extract_fields(Declared)

    assert fields["title"].description == "Doc wins."
    assert fields["note"].description == "Comment only."
    assert fields["raw"].description == "From annotation metadata."
    assert fields["plain"].description is None


def test_model_field_contracts_uses_annotation_fallback_without_fields_entry() -> None:
    class FallbackTask(BaseModel):
        __tablename__ = "field_docs_fallback_tasks"

        title: Annotated[str, _DescribedMetadata("Fields-entry fallback.")] = mapped_column(
            String(40)
        )
        plain: Mapped[str] = mapped_column(String(40))

    FallbackTask.__fields__.pop("title")

    contracts = model_field_contracts(FallbackTask)

    assert contracts["title"].description == "Fields-entry fallback."
    assert contracts["plain"].description is None


def test_mapped_model_schema_carries_canonical_field_descriptions() -> None:
    class SchemaTask(BaseModel):
        __tablename__ = "field_docs_schema_tasks"

        title: Mapped[str] = mapped_column(String(100), doc="Short title identifying the task.")
        note: Mapped[str | None] = mapped_column(String(100), comment="Free-form note.")
        code: Mapped[str] = mapped_column(String(20))

    schema = annotation_to_schema(SchemaTask)

    assert schema["properties"]["title"]["description"] == "Short title identifying the task."
    note_schema = schema["properties"]["note"]
    assert note_schema["description"] == "Free-form note."
    assert any(branch == {"type": "null"} for branch in note_schema["anyOf"])
    assert "description" not in schema["properties"]["code"]


def test_descriptions_leave_mapped_model_schema_shape_unchanged() -> None:
    class DescribedTask(BaseModel):
        __tablename__ = "field_docs_described_shapes"

        title: Mapped[str | None] = mapped_column(String(100), doc="Short title.")
        code: Mapped[str] = mapped_column(String(20))

    class PlainTask(BaseModel):
        __tablename__ = "field_docs_plain_shapes"

        title: Mapped[str | None] = mapped_column(String(100))
        code: Mapped[str] = mapped_column(String(20))

    def strip_descriptions(node: Any) -> Any:
        if isinstance(node, list):
            return [strip_descriptions(item) for item in node]
        if not isinstance(node, dict):
            return node
        return {
            key: strip_descriptions(value) for key, value in node.items() if key != "description"
        }

    described = strip_descriptions(annotation_to_schema(DescribedTask))
    plain = annotation_to_schema(PlainTask)

    assert described == plain


def test_openapi_model_schema_carries_descriptions_on_outer_schemas() -> None:
    class ExportTask(BaseModel):
        __tablename__ = "field_docs_export_tasks"

        title: Mapped[str] = mapped_column(String(100), doc="Short title identifying the task.")
        note: Mapped[str | None] = mapped_column(String(100), comment="Free-form note.")
        code: Mapped[str] = mapped_column(String(20))

    schema = openapi_build._build_model_schema(ExportTask)

    assert schema["properties"]["title"]["description"] == "Short title identifying the task."
    note_schema = schema["properties"]["note"]
    assert note_schema["description"] == "Free-form note."
    assert any(branch == {"type": "null"} for branch in note_schema["anyOf"])
    assert "description" not in schema["properties"]["code"]
