from __future__ import annotations

from typing import Any, List, Tuple

import pytest
from lancedb.query import MatchQuery
from stackemic.adapters.lancedb.query import compile_structured_filter, compile_vector_query
from stackemic.adapters.lancedb.schema import VectorSchema, vector_schema_for
from stackemic.vectors.model import Vector, VectorModel
from stackemic.vectors.query import VectorQuery


class TestVectorSchema:
    def test_source_field_fallback_to_field(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            embedding: Vector[128]

        schema = VectorSchema(Doc)
        assert schema.source_field == "embedding"
        assert schema.dimensions == 128

    def test_table_name_resolved_with_context(self) -> None:
        class Chunk(VectorModel):
            __tablename__ = "{main}_chunks"
            vec: Vector[64]

        schema = VectorSchema(Chunk, main="articles")
        assert schema.table_name == "articles_chunks"

    def test_field_names(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            title: str
            vec: Vector[8]

        schema = VectorSchema(Doc)
        assert "title" in schema.field_names()
        assert "vec" in schema.field_names()

    def test_serialize_includes_non_null_fields(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            title: str
            vec: Vector[8]

        instance = Doc(title="hello", vec=[0.1, 0.2])
        schema = VectorSchema(Doc)
        data = schema.serialize(instance)
        assert data["title"] == "hello"
        assert data["vec"] == [0.1, 0.2]

    def test_serialize_skips_none_fields(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            title: str
            vec: Vector[8]

        instance = Doc(title="hello")
        schema = VectorSchema(Doc)
        data = schema.serialize(instance)
        assert data["title"] == "hello"
        assert "vec" not in data

    def test_vector_column_explicit(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            embedding: Vector[384]

        schema = VectorSchema(Doc)
        assert schema.vector_column == "embedding"

    def test_vector_alias_fields_serialize_like_float_lists(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            vector: Vector[3]

        schema = VectorSchema(Doc)
        assert schema.field_names() == ["id", "vector"]
        assert schema.serialize(Doc(id="1", vector=[0.1, 0.2, 0.3]))["vector"] == [
            0.1,
            0.2,
            0.3,
        ]


class TestVectorSchemaFor:
    def test_returns_vector_schema(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            vec: Vector[64]

        result = vector_schema_for(Doc)
        assert isinstance(result, VectorSchema)
        assert result.dimensions == 64
        assert result.table_name == "docs"

    def test_returns_vector_schema_with_context(self) -> None:
        class Chunk(VectorModel):
            __tablename__ = "{main}_segments"
            vec: Vector[64]

        result = vector_schema_for(Chunk, main="files")
        assert result.table_name == "files_segments"


class TestVectorSchemaEdgeCases:
    def test_serialize_with_empty_fields(self) -> None:
        class Bare(VectorModel):
            __tablename__ = "bare"
            vec: Vector[8]

        schema = VectorSchema(Bare)
        data = schema.serialize(Bare(vec=[0.1]))
        assert data == {"vec": [0.1]}


class TestStructuredFilters:
    def test_range_filter_compiles_safely(self) -> None:
        assert compile_structured_filter({"score": {"$gte": 0.5, "$lt": 1.0}}) == (
            "`score` >= 0.5 AND `score` < 1.0"
        )

    def test_or_filter_compiles_grouped_expressions(self) -> None:
        assert compile_structured_filter({"$or": [{"kind": "doc"}, {"kind": "code"}]}) == (
            "((`kind` = 'doc') OR (`kind` = 'code'))"
        )

    def test_prefix_filter_escapes_like_wildcards(self) -> None:
        assert compile_structured_filter({"path": {"$prefix": "src_%"}}) == (
            "`path` LIKE 'src\\_\\%%' ESCAPE '\\'"
        )

    def test_contains_filter_compiles_without_string_interpolation(self) -> None:
        assert compile_structured_filter({"tags": {"$contains": "python"}}) == (
            "array_contains(`tags`, 'python')"
        )

    def test_unsupported_operator_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="Unsupported LanceDB filter operator"):
            compile_structured_filter({"tags": {"$regex": ".*"}})


# ---------------------------------------------------------------------------
# Query compilation helpers (fake LanceDB table tests)
# ---------------------------------------------------------------------------


class FakeBuilder:
    """Records chained LanceDB query builder calls for verification."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Any]] = []

    def search(self, query: Any) -> "FakeBuilder":
        self.calls.append(("search", query))
        return self

    def where(self, expr: str) -> "FakeBuilder":
        self.calls.append(("where", expr))
        return self

    def vector(self, value: Any) -> "FakeBuilder":
        self.calls.append(("vector", value))
        return self

    def text(self, value: str) -> "FakeBuilder":
        self.calls.append(("text", value))
        return self

    def select(self, fields: List[str]) -> "FakeBuilder":
        self.calls.append(("select", fields))
        return self

    def limit(self, n: int) -> "FakeBuilder":
        self.calls.append(("limit", n))
        return self

    def distance_type(self, metric: str) -> "FakeBuilder":
        self.calls.append(("distance_type", metric))
        return self


class FakeTable:
    """Fake LanceDB table returning a recording FakeBuilder on .search()."""

    def search(self, query: Any = None, **kwargs: Any) -> FakeBuilder:
        builder = FakeBuilder().search(query)
        if kwargs:
            builder.calls.append(("search_kwargs", kwargs))
        return builder


class TestCompileVectorQuery:
    """Tests for compile_vector_query using fake LanceDB table objects."""

    def test_semantic_search(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).semantic([0.1, 0.2, 0.3])
        builder = compile_vector_query(table, query)
        assert builder.calls[0] == ("search", [0.1, 0.2, 0.3])
        assert (
            "search_kwargs",
            {"query_type": "vector", "vector_column_name": "vector"},
        ) in builder.calls

    def test_fts_search(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).fts("hello world")
        builder = compile_vector_query(table, query)
        assert builder.calls[0] == ("search", "hello world")
        assert ("search_kwargs", {"query_type": "fts"}) in builder.calls

    def test_fts_search_uses_configured_text_column(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).fts("hello world", field="body")
        builder = compile_vector_query(table, query)
        assert ("search_kwargs", {"query_type": "fts", "fts_columns": "body"}) in builder.calls

    def test_fuzzy_search_uses_match_query(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).fuzzy(
            "stakemic",
            field="body",
            fuzziness=2,
            max_expansions=10,
        )

        builder = compile_vector_query(table, query)

        match_query = builder.calls[0][1]
        assert isinstance(match_query, MatchQuery)
        assert match_query.query == "stakemic"
        assert match_query.column == "body"
        assert match_query.fuzziness == 2
        assert match_query.max_expansions == 10

    def test_fuzzy_hybrid_uses_match_query_for_text_component(self) -> None:
        table = FakeTable()
        query = (
            VectorQuery.from_model(None)
            .fuzzy("stakemic", field="body", fuzziness=1)
            .hybrid(vector=[0.1, 0.2])
        )

        builder = compile_vector_query(table, query)

        text_query = next(value for name, value in builder.calls if name == "text")
        assert isinstance(text_query, MatchQuery)
        assert text_query.query == "stakemic"
        assert text_query.column == "body"
        assert text_query.fuzziness == 1

    def test_hybrid_search(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).hybrid(vector=[0.1, 0.2], fts_query="hello")
        builder = compile_vector_query(table, query)
        assert builder.calls[0] == ("search", None)
        assert (
            "search_kwargs",
            {"query_type": "hybrid", "vector_column_name": "vector"},
        ) in builder.calls
        assert ("vector", [0.1, 0.2]) in builder.calls
        assert ("text", "hello") in builder.calls

    def test_hybrid_requires_vector_and_text(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).fts("text").hybrid()

        with pytest.raises(ValueError, match="requires both vector and fts_query"):
            compile_vector_query(table, query)

    def test_semantic_search_uses_model_embedding_field(self) -> None:
        class Doc(VectorModel):
            __tablename__ = "docs"
            embedding: Vector[2]

        table = FakeTable()
        query = VectorQuery.from_model(Doc).semantic([0.1, 0.2])

        builder = compile_vector_query(table, query)

        assert (
            "search_kwargs",
            {"query_type": "vector", "vector_column_name": "embedding"},
        ) in builder.calls

    def test_applies_dict_filters(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).semantic([0.1]).where({"status": "active", "count": 5})
        builder = compile_vector_query(table, query)
        where_calls = [c for c in builder.calls if c[0] == "where"]
        assert len(where_calls) == 1
        expr = where_calls[0][1]
        assert "`status` = 'active'" in expr
        assert "`count` = 5" in expr

    def test_dict_filter_escapes_string_literals(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).semantic([0.1]).where({"status": "Bob's docs"})
        builder = compile_vector_query(table, query)
        where_calls = [c for c in builder.calls if c[0] == "where"]
        assert where_calls == [("where", "`status` = 'Bob''s docs'")]

    def test_dict_filter_rejects_unsafe_identifiers(self) -> None:
        table = FakeTable()
        query = (
            VectorQuery.from_model(None)
            .semantic([0.1])
            .where({"status; DROP TABLE docs": "active"})
        )

        with pytest.raises(ValueError, match="Unsafe LanceDB filter identifier"):
            compile_vector_query(table, query)

    def test_dict_filter_supports_null_bool_and_in_values(self) -> None:
        table = FakeTable()
        query = (
            VectorQuery.from_model(None)
            .semantic([0.1])
            .where({"deleted_at": None, "active": True, "kind": ["a", "b"]})
        )

        builder = compile_vector_query(table, query)

        assert (
            "where",
            "`deleted_at` IS NULL AND `active` = TRUE AND `kind` IN ('a', 'b')",
        ) in builder.calls

    def test_applies_select(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).semantic([0.1]).select(["id", "title"])
        builder = compile_vector_query(table, query)
        assert ("select", ["id", "title"]) in builder.calls

    def test_applies_limit(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).semantic([0.1]).limit(20)
        builder = compile_vector_query(table, query)
        assert ("limit", 20) in builder.calls

    def test_unsupported_mode_raises(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None)
        object.__setattr__(query, "mode", "unsupported")
        raised = False
        try:
            compile_vector_query(table, query)
        except NotImplementedError:
            raised = True
        assert raised

    def test_no_filters_skips_where(self) -> None:
        table = FakeTable()
        query = VectorQuery.from_model(None).semantic([0.1])
        builder = compile_vector_query(table, query)
        where_calls = [c for c in builder.calls if c[0] == "where"]
        assert where_calls == []

    def test_full_pipeline(self) -> None:
        table = FakeTable()
        query = (
            VectorQuery.from_model(None)
            .semantic([1.0, 2.0])
            .where({"category": "book", "price__lt": 100})
            .select(["id", "title"])
            .limit(5)
        )
        builder = compile_vector_query(table, query)
        assert builder.calls[0] == ("search", [1.0, 2.0])
        assert ("where", "`category` = 'book' AND `price` < 100") in builder.calls
        assert ("select", ["id", "title"]) in builder.calls
        assert ("limit", 5) in builder.calls
