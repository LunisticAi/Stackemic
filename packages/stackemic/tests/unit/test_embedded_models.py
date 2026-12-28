from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder, EmbeddingIdentity
from stackemic.vectors import Embedded, VectorError, VectorModel, Vectors
from stackemic.vectors.embedded import embedded_index_specs
from stackemic.vectors.embedded_models import (
    build_embedded_model,
    resolve_embedded_model,
    source_model_of,
)


class ModelDoc(Stack(BaseModel)):
    __tablename__ = "model_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")


class ModelTenantDoc(Stack(BaseModel)):
    __tablename__ = "model_tenant_docs"
    __tenant_key__ = "tenant_id"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40))
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")


class ModelSplitDoc(Stack(BaseModel)):
    __tablename__ = "model_split_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic", index="short_titles")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic", index="bodies")


def _identity(dimensions: int = 3) -> EmbeddingIdentity:
    return DeterministicEmbedder(dimensions).identity


def _spec(model: type, index: str = "semantic"):
    return next(spec for spec in embedded_index_specs(model) if spec.index == index)


def test_generated_class_name_table_fields_and_dimensions() -> None:
    generated = build_embedded_model(_spec(ModelDoc), _identity(3))

    assert issubclass(generated, VectorModel)
    assert generated.__name__ == "ModelDocSemanticEmbedding"
    assert generated.resolve_tablename() == "model_docs__semantic"
    assert set(generated.__fields__) >= {"id", "text", "source_hash", "vector"}
    assert generated.get_embedding_field() == "vector"
    assert generated.get_embedding_dimension() == 3
    assert generated.get_embedding_name() == "semantic"
    assert generated.get_vector_spec()["source"] == "ModelDoc"
    assert source_model_of(generated) is ModelDoc


def test_tenant_scoped_models_get_a_tenant_field() -> None:
    generated = build_embedded_model(_spec(ModelTenantDoc), _identity(2))

    assert generated.get_vector_spec()["tenant_key"] == "tenant_id"
    assert "tenant_id" in generated.__fields__


def test_index_names_with_underscores_become_camel_case() -> None:
    generated = build_embedded_model(_spec(ModelSplitDoc, "short_titles"), _identity(3))

    assert generated.__name__ == "ModelSplitDocShortTitlesEmbedding"
    assert generated.resolve_tablename() == "model_split_docs__short_titles"


def test_building_twice_reuses_the_class_and_other_dimensions_raise() -> None:
    first = build_embedded_model(_spec(ModelDoc), _identity(3))

    assert build_embedded_model(_spec(ModelDoc), _identity(3)) is first
    with pytest.raises(TypeError, match="cannot change"):
        build_embedded_model(_spec(ModelDoc), _identity(5))


def test_resolve_embedded_model_rules() -> None:
    build_embedded_model(_spec(ModelDoc), _identity(3))
    for index in ("short_titles", "bodies"):
        build_embedded_model(_spec(ModelSplitDoc, index), _identity(3))

    assert resolve_embedded_model(ModelDoc).__name__ == "ModelDocSemanticEmbedding"
    assert (
        resolve_embedded_model(ModelSplitDoc, "bodies").__name__ == "ModelSplitDocBodiesEmbedding"
    )
    with pytest.raises(VectorError, match="several embedded indexes; pass index="):
        resolve_embedded_model(ModelSplitDoc)
    with pytest.raises(VectorError, match="no embedded index 'nope'"):
        resolve_embedded_model(ModelSplitDoc, "nope")
    with pytest.raises(VectorError, match="no Embedded columns"):
        resolve_embedded_model(VectorModel)


def _app(tmp_path: Path, **kwargs) -> Stackemic:
    options = {
        "stacks": [ModelDoc],
        "database": SQLite(str(tmp_path / "docs.db")),
        "project_root": tmp_path,
        "mode": "dev",
        "schema_management": SchemaManagementConfig(mode="bootstrap"),
        "vectors": LanceDB(uri=str(tmp_path / "lancedb")),
        "jobs": {},
        "embeddings": {"semantic": DeterministicEmbedder(3)},
    }
    options.update(kwargs)
    return Stackemic("embedded-models", **options)


def test_boot_builds_the_vector_models_and_vectors_resolves_them(tmp_path: Path) -> None:
    app = _app(tmp_path)

    generated = app.embedded_indexes[(ModelDoc, "semantic")]
    assert generated.get_embedding_dimension() == 3
    assert Vectors.resource(ModelDoc).model_cls is generated
    assert Vectors(ModelDoc)._model_cls is generated
    assert Vectors.resource(ModelDoc, index="semantic").model_cls is generated


def test_boot_without_vectors_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(
        TypeError, match=r"ModelDoc has Embedded columns; pass Stackemic\(.*vectors="
    ):
        _app(tmp_path, vectors=None)


def test_boot_without_jobs_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match=r"ModelDoc has Embedded columns; pass Stackemic\(.*jobs="):
        _app(tmp_path, jobs=None)


def test_boot_with_an_unknown_embedding_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="unknown embedding 'semantic'"):
        _app(tmp_path, embeddings={"other": DeterministicEmbedder(3)})
