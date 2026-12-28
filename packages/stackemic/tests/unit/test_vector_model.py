"""Canonical VectorModel declaration and metadata tests."""

from __future__ import annotations

from typing import Literal, get_origin

import pytest
from stackemic.vectors import Embed, Key, Revision, Scope, Tenant, Vector
from stackemic.vectors.model import VectorModel, VectorModelMetaError


def test_role_markers_resolve_to_persisted_value_types() -> None:
    class Document(VectorModel):
        __tablename__ = "vector_role_types"

        id: Key[str]
        tenant_id: Tenant[str]
        workspace_id: Scope[str]
        revision: Revision[str]
        text: Embed[Literal["semantic"]]
        vector: Vector[1536]

    assert Document.__fields__["id"]["python_type"] is str
    assert Document.__fields__["tenant_id"]["python_type"] is str
    assert Document.__fields__["workspace_id"]["python_type"] is str
    assert Document.__fields__["revision"]["python_type"] is str
    assert Document.__fields__["text"]["python_type"] is str
    assert get_origin(Document.__fields__["vector"]["python_type"]) is list


def test_vector_field_owns_embedding_metadata() -> None:
    class Document(VectorModel):
        __tablename__ = "vector_field_metadata"

        id: Key[str]
        text: Embed[Literal["semantic"]]
        vector: Vector[1536]

    assert Document.get_embedding_field() == "vector"
    assert Document.get_embedding_dimension() == 1536
    assert Document.get_embedding_name() == "semantic"
    assert Document.get_vector_spec() == {
        "upsert_key": "id",
        "text_field": "text",
        "tablename": "vector_field_metadata",
        "embedding": {"name": "semantic", "field": "vector", "dimension": 1536},
    }


def test_optional_vector_field_preserves_dimension() -> None:
    class Document(VectorModel):
        __tablename__ = "optional_vector_field"

        text: Embed[Literal["semantic"]]
        vector: Vector[384] | None = None

    assert Document.get_embedding_field() == "vector"
    assert Document.get_embedding_dimension() == 384


def test_embedding_selection_is_inherited_and_can_be_specialized() -> None:
    class BaseDocument(VectorModel):
        __tablename__ = "base_named_embedding"

        text: Embed[Literal["semantic"]]
        vector: Vector[384]

    class CompactDocument(BaseDocument):
        __tablename__ = "compact_named_embedding"

        text: Embed[Literal["compact"]]

    assert BaseDocument.get_embedding_name() == "semantic"
    assert CompactDocument.get_embedding_name() == "compact"
    assert CompactDocument.get_embedding_dimension() == 384


@pytest.mark.parametrize("dimensions", [0, -1, True, "384"])
def test_vector_dimensions_must_be_positive_integer(dimensions: object) -> None:
    with pytest.raises(TypeError, match="positive integer"):
        Vector[dimensions]  # type: ignore[index]


@pytest.mark.parametrize("name", ["", " ", " semantic ", 1, None])
def test_embedding_name_must_be_non_empty_string(name: object) -> None:
    with pytest.raises(TypeError, match="non-empty string"):
        Embed[Literal[name]]  # type: ignore[index,valid-type]


def test_bare_embed_role_is_rejected() -> None:
    with pytest.raises(VectorModelMetaError, match=r'Embed\[Literal\["name"\]\]'):

        class BareEmbed(VectorModel):
            __tablename__ = "bare_embed"

            text: Embed
            vector: Vector[3]


def test_exactly_one_dimensioned_vector_field_is_required() -> None:
    with pytest.raises(VectorModelMetaError, match=r"exactly one Vector\[dimensions\]"):

        class MissingVector(VectorModel):
            __tablename__ = "missing_vector_field"

            text: str

    with pytest.raises(VectorModelMetaError, match=r"exactly one Vector\[dimensions\]"):

        class MultipleVectors(VectorModel):
            __tablename__ = "multiple_vector_fields"

            primary: Vector[3]
            secondary: Vector[3]


def test_removed_embedding_and_sync_metadata_fail_closed() -> None:
    with pytest.raises(VectorModelMetaError, match="__embedding__ has been removed"):

        class LegacyEmbedding(VectorModel):
            __tablename__ = "legacy_embedding"
            __embedding__ = {"field": "vector", "dimension": 384}

            vector: Vector[384]

    with pytest.raises(VectorModelMetaError, match="__sync__ has been removed"):

        class LegacySync(VectorModel):
            __tablename__ = "legacy_sync"
            __sync__ = "manual"

            vector: Vector[384]


def test_tenant_scope_and_revision_roles_are_distinct() -> None:
    class WorkspaceDocument(VectorModel):
        __tablename__ = "workspace_document_roles"

        id: Key[str]
        tenant_id: Tenant[str]
        workspace_id: Scope[str]
        revision: Revision[str]
        text: Embed[Literal["semantic"]]
        vector: Vector[3]

    assert WorkspaceDocument.get_vector_spec() == {
        "upsert_key": "id",
        "tenant_key": "tenant_id",
        "scope_key": "workspace_id",
        "revision_key": "revision",
        "text_field": "text",
        "tablename": "workspace_document_roles",
        "embedding": {"name": "semantic", "field": "vector", "dimension": 3},
    }


def test_duplicate_or_combined_role_fields_are_rejected() -> None:
    with pytest.raises(VectorModelMetaError, match="Multiple fields declare vector role"):

        class DuplicateKeys(VectorModel):
            __tablename__ = "duplicate_vector_keys"

            first_id: Key[str]
            second_id: Key[str]
            vector: Vector[3]

    with pytest.raises(VectorModelMetaError, match="must use distinct fields"):

        class CombinedTenantScope(VectorModel):
            __tablename__ = "combined_tenant_scope"

            partition: Tenant[Scope[str]]
            vector: Vector[3]


def test_source_and_source_ids_are_validated_together() -> None:
    with pytest.raises(VectorModelMetaError, match="declares __source__ but not __source_ids__"):

        class SourceWithoutIds(VectorModel):
            __tablename__ = "source_without_ids"
            __source__ = "Document"

            vector: Vector[3]

    with pytest.raises(VectorModelMetaError, match="declares __source_ids__ but not __source__"):

        class IdsWithoutSource(VectorModel):
            __tablename__ = "ids_without_source"
            __source_ids__ = ["document_id"]

            vector: Vector[3]

    class SourceProjection(VectorModel):
        __tablename__ = "source_projection"
        __source__ = "Document"
        __source_ids__ = ["document_id"]

        document_id: str
        vector: Vector[3]

    assert SourceProjection.get_vector_spec()["source"] == "Document"
    assert SourceProjection.get_vector_spec()["source_ids"] == ["document_id"]


def test_tablename_templates_resolve_and_unknown_placeholders_fail() -> None:
    class Chunk(VectorModel):
        __tablename__ = "{main}_chunks"

        vector: Vector[3]

    assert Chunk.resolve_tablename(main="documents") == "documents_chunks"

    with pytest.raises(VectorModelMetaError, match="unknown template placeholder"):

        class InvalidTemplate(VectorModel):
            __tablename__ = "{workspace}_chunks"

            vector: Vector[3]


def test_vector_config_refuses_a_backend_name_and_names_the_app_option() -> None:
    with pytest.raises(VectorModelMetaError, match=r"does not select a backend.*vectors="):

        class NamedBackend(VectorModel):
            __tablename__ = "named_backend"
            __vector__ = {"backend": "something-else"}

            vector: Vector[3]


def test_vector_config_validates_fts_metadata() -> None:
    class FuzzyDocument(VectorModel):
        __tablename__ = "fuzzy_vector_config"
        __vector__ = {
            "fts": {
                "field": "text",
                "fuzziness": 1,
                "max_expansions": 25,
                "index": {"stem": False},
            },
        }

        text: str
        vector: Vector[3]

    assert FuzzyDocument.get_vector_spec()["fts"]["field"] == "text"

    with pytest.raises(VectorModelMetaError, match="unsupported keys"):

        class UnknownFtsOption(VectorModel):
            __tablename__ = "unknown_fts_option"
            __vector__ = {"fts": {"field": "text", "unknown": True}}

            text: str
            vector: Vector[3]

    with pytest.raises(VectorModelMetaError, match="requires .*stem.*False"):

        class StemmedFuzzy(VectorModel):
            __tablename__ = "stemmed_fuzzy"
            __vector__ = {"fts": {"field": "text", "fuzziness": 1, "index": {"stem": True}}}

            text: str
            vector: Vector[3]


def test_vector_config_declares_filter_indexes_on_scalar_fields() -> None:
    class FilteredDocument(VectorModel):
        __tablename__ = "filtered_vector_config"
        __vector__ = {"filter_indexes": {"tenant_id": "bitmap", "generation": "btree"}}

        id: Key[str]
        tenant_id: Tenant[str]
        generation: int
        vector: Vector[3]

    assert FilteredDocument.get_vector_spec()["filter_indexes"] == {
        "tenant_id": "bitmap",
        "generation": "btree",
    }

    with pytest.raises(VectorModelMetaError, match="'btree' or 'bitmap'"):

        class UnknownKind(VectorModel):
            __tablename__ = "unknown_filter_index_kind"
            __vector__ = {"filter_indexes": {"kind": "hash"}}

            kind: str
            vector: Vector[3]

    with pytest.raises(VectorModelMetaError, match="must name a declared model field"):

        class UndeclaredField(VectorModel):
            __tablename__ = "undeclared_filter_index_field"
            __vector__ = {"filter_indexes": {"missing": "btree"}}

            kind: str
            vector: Vector[3]

    with pytest.raises(VectorModelMetaError, match="must name a scalar field"):

        class VectorField(VectorModel):
            __tablename__ = "vector_filter_index_field"
            __vector__ = {"filter_indexes": {"vector": "btree"}}

            vector: Vector[3]

    with pytest.raises(VectorModelMetaError, match="non-empty dict"):

        class EmptyIndexes(VectorModel):
            __tablename__ = "empty_filter_indexes"
            __vector__ = {"filter_indexes": {}}

            vector: Vector[3]


def test_vector_model_is_not_sql_mapped() -> None:
    class Document(VectorModel):
        __tablename__ = "non_sql_vector_model"

        vector: Vector[3]

    assert Document._is_concrete_mapped_model() is False
    assert not hasattr(Document, "__table__")
