from __future__ import annotations

import pytest
from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import BaseModel, Stack, Stackemic
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import Embedded
from stackemic.vectors.embedded import EmbeddedMarker, compose_text, embedded_index_specs


class TwoColumnDoc(Stack(BaseModel)):
    __tablename__ = "embedded_two_column_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")
    status: Mapped[str] = mapped_column(String(20), default="new")


class SplitDoc(Stack(BaseModel)):
    __tablename__ = "embedded_split_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic", index="titles")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic", index="bodies")


class CustomTextDoc(Stack(BaseModel)):
    __tablename__ = "embedded_custom_text_docs"
    __embedded__ = {"semantic": {"text": lambda row: f"# {row.title}\n\n{row.body}"}}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")


class TenantDoc(Stack(BaseModel)):
    __tablename__ = "embedded_tenant_docs"
    __tenant_key__ = "tenant_id"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40))
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")


class PlainDoc(Stack(BaseModel)):
    __tablename__ = "embedded_plain_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    body: Mapped[str] = mapped_column(Text)


def test_embedded_returns_the_same_mapped_column_and_marks_the_table_column() -> None:
    column = mapped_column(Text)

    assert Embedded(column, "semantic") is column
    assert column.column.info["stackemic_embedded"] == EmbeddedMarker("semantic", "semantic")
    assert TwoColumnDoc.__table__.c.title.info["stackemic_embedded"].index == "semantic"
    assert "stackemic_embedded" not in TwoColumnDoc.__table__.c.status.info


def test_two_columns_of_one_index_form_one_spec_in_table_order() -> None:
    (spec,) = embedded_index_specs(TwoColumnDoc)

    assert (spec.index, spec.embedding, spec.columns) == ("semantic", "semantic", ("title", "body"))
    assert spec.primary_key == "id"
    assert spec.tenant_key is None
    assert spec.text is None


def test_index_option_splits_the_columns_into_indexes() -> None:
    specs = {spec.index: spec for spec in embedded_index_specs(SplitDoc)}

    assert set(specs) == {"titles", "bodies"}
    assert specs["titles"].columns == ("title",)
    assert specs["titles"].embedding == "semantic"


def test_default_text_joins_the_non_null_columns_and_the_option_overrides_it() -> None:
    (default,) = embedded_index_specs(TwoColumnDoc)
    (custom,) = embedded_index_specs(CustomTextDoc)
    row = TwoColumnDoc(title="T", body="B")

    assert compose_text(default, row) == "T\n\nB"
    assert compose_text(default, TwoColumnDoc(title="T", body=None)) == "T"
    assert compose_text(custom, CustomTextDoc(title="T", body="B")) == "# T\n\nB"


def test_tenant_key_comes_from_the_model() -> None:
    (spec,) = embedded_index_specs(TenantDoc)

    assert spec.tenant_key == "tenant_id"


def test_a_model_without_embedded_columns_has_no_specs_and_no_sync_job() -> None:
    assert embedded_index_specs(PlainDoc) == ()
    assert not hasattr(PlainDoc, "embedded_index_sync")


@pytest.mark.parametrize("value", [object(), "title", None])
def test_embedded_rejects_a_non_mapped_column(value: object) -> None:
    with pytest.raises(TypeError, match="mapped_column"):
        Embedded(value, "semantic")


@pytest.mark.parametrize("name", ["", " semantic", 1])
def test_embedded_rejects_bad_names(name: object) -> None:
    with pytest.raises(TypeError, match="non-empty"):
        Embedded(mapped_column(Text), name)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="non-empty"):
        Embedded(mapped_column(Text), "semantic", index=name)  # type: ignore[arg-type]


def test_mixed_embeddings_in_one_index_are_rejected() -> None:
    with pytest.raises(TypeError, match="mixes embeddings"):

        class Mixed(Stack(BaseModel)):
            __tablename__ = "embedded_mixed_docs"

            id: Mapped[int] = mapped_column(Integer, primary_key=True)
            a: Mapped[str] = Embedded(mapped_column(Text), "one", index="shared")
            b: Mapped[str] = Embedded(mapped_column(Text), "two", index="shared")


def test_a_composite_primary_key_is_rejected() -> None:
    with pytest.raises(TypeError, match="exactly one primary-key"):

        class Composite(Stack(BaseModel)):
            __tablename__ = "embedded_composite_docs"

            a: Mapped[int] = mapped_column(Integer, primary_key=True)
            b: Mapped[int] = mapped_column(Integer, primary_key=True)
            body: Mapped[str] = Embedded(mapped_column(Text), "semantic")


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"missing": {"text": str}}, "unknown indexes"),
        ({"semantic": {"other": 1}}, "unknown options"),
        ({"semantic": {"text": "not callable"}}, "callable"),
    ],
)
def test_bad_embedded_options_are_rejected(options: dict, message: str) -> None:
    with pytest.raises(TypeError, match=message):

        class BadOptions(Stack(BaseModel)):
            __tablename__ = f"embedded_bad_options_{abs(hash(message))}"
            __embedded__ = options

            id: Mapped[int] = mapped_column(Integer, primary_key=True)
            body: Mapped[str] = Embedded(mapped_column(Text), "semantic")


def test_a_stack_with_embedded_columns_has_the_private_sync_job(tmp_path) -> None:
    assert "embedded_index_sync" in TwoColumnDoc._subclass_job_methods
    app = Stackemic(
        "embedded-columns",
        stacks=[TwoColumnDoc],
        database=SQLite(str(tmp_path / "docs.db")),
        project_root=tmp_path,
        mode="dev",
        jobs={},
        vectors=LanceDB(uri=str(tmp_path / "lancedb")),
        embeddings={"semantic": DeterministicEmbedder(3)},
    )

    assert any(
        spec.method_name == "embedded_index_sync" and spec.owner == "TwoColumnDoc"
        for spec in app.config.iter_jobs()
    )


def test_a_user_method_named_like_the_sync_job_is_rejected() -> None:
    with pytest.raises(TypeError, match="reserved"):

        class Clash(Stack(BaseModel)):
            __tablename__ = "embedded_clash_docs"

            id: Mapped[int] = mapped_column(Integer, primary_key=True)
            body: Mapped[str] = Embedded(mapped_column(Text), "semantic")

            async def embedded_index_sync(self) -> None: ...
