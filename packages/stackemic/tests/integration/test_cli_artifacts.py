"""Integration tests for CLI artifact generation.

Covers:
- generate_json_for_stack produces valid router JSON
- _generate_openapi produces valid OpenAPI 3.1 schema
- _collect_model_catalog produces model catalog
- End-to-end: all artifacts generated from models
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Sequence, TypedDict

import pytest
from stackemic import DELETE, GET, POST, STREAM, BaseModel, Session, Stack
from stackemic.core.stacks.stack import Stack as StackFactory
from stackemic.schema import JSON, DateTime, Mapped, String, mapped_column

# ---------------------------------------------------------------------------
# Test models
# ---------------------------------------------------------------------------


class Article(BaseModel):
    __tablename__ = "cli_articles"

    id: int

    @GET("")
    def list(self):
        return []

    @GET("/{id}")
    def get(self, id: int):
        return {"id": id}

    @POST("")
    def create(self, title: str, body: str):
        return {"title": title, "body": body}

    @DELETE("/{id}")
    def delete(self, id: int):
        return {}


class Comment(BaseModel):
    __tablename__ = "cli_comments"

    id: int

    @GET("")
    def list(self):
        return []

    @POST("")
    def create(self, article_id: int, text: str):
        return {"article_id": article_id, "text": text}


class ScreenPayload(TypedDict):
    name: str
    title: str
    components: list[dict[str, str]]


class WireframePayload(TypedDict):
    name: str
    screens: list[ScreenPayload]


class Wireframe(BaseModel):
    __tablename__ = "cli_wireframes"

    id: int

    @GET("")
    def get(self) -> WireframePayload:
        return {"name": "Home", "screens": []}


# ---------------------------------------------------------------------------
# Tests: generate_json_for_stack
# ---------------------------------------------------------------------------


class TestGenerateJsonForStack:
    """generate_json_for_stack produces router JSON."""

    def test_single_model_produces_routes(self):
        from stackemic.tooling.cli import generate_json_for_stack

        result = generate_json_for_stack(StackFactory, [Article])
        assert isinstance(result, dict)
        assert len(result) > 0

    def test_multiple_models_produces_routes(self):
        from stackemic.tooling.cli import generate_json_for_stack

        result = generate_json_for_stack(StackFactory, [Article, Comment])
        assert isinstance(result, dict)
        assert len(result) > 0

    def test_routes_are_json_serializable(self):
        from stackemic.tooling.cli import generate_json_for_stack

        result = generate_json_for_stack(StackFactory, [Article])
        serialized = json.dumps(result)
        assert len(serialized) > 10


# ---------------------------------------------------------------------------
# Tests: _generate_openapi
# ---------------------------------------------------------------------------


class TestGenerateOpenapi:
    """_generate_openapi produces OpenAPI 3.1 schema."""

    def test_produces_valid_openapi_structure(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Article], base_url="/api")
        assert isinstance(result, dict)
        assert result.get("openapi") == "3.1.0"
        assert "info" in result
        assert "paths" in result

    def test_paths_include_model_routes(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Article], base_url="/api")
        paths = result.get("paths", {})
        assert len(paths) > 0

        for path, methods in paths.items():
            assert isinstance(methods, dict)
            for method in methods:
                assert method in ("get", "post", "put", "patch", "delete", "options", "head")

    def test_operations_have_operation_id(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Article], base_url="/api")
        paths = result.get("paths", {})
        for path, methods in paths.items():
            for method, op in methods.items():
                if isinstance(op, dict):
                    assert "operationId" in op, f"Missing operationId in {method} {path}"
                    assert isinstance(op.get("x-stackemic-route"), dict), (
                        f"Missing x-stackemic-route in {method} {path}"
                    )

    def test_path_params_included(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Article], base_url="/api")
        paths = result.get("paths", {})

        param_paths = [p for p in paths if "{id}" in p]
        assert len(param_paths) > 0, "Should have path with {id} parameter"

        for p in param_paths:
            methods = paths[p]
            for method, op in methods.items():
                if isinstance(op, dict) and "parameters" in op:
                    params = op["parameters"]
                    id_params = [pp for pp in params if pp.get("name") == "id"]
                    assert len(id_params) > 0
                    assert id_params[0]["in"] == "path"

    def test_list_return_without_model_ref_uses_inline_item_schema(self):
        from stackemic.tooling.cli import _generate_openapi

        class Metrics(BaseModel):
            __tablename__ = "cli_metrics"

            id: int

            @GET("")
            def list(self) -> list[int]:
                return [1, 2, 3]

        result = _generate_openapi(StackFactory, [Metrics], base_url="/api")
        operation = result["paths"]["/api/cli_metrics"]["get"]
        schema = operation["responses"]["200"]["content"]["application/json"]["schema"]

        assert schema["type"] == "array"
        assert "items" in schema
        assert schema["items"] == {"type": "integer"}
        assert schema["items"].get("$ref") is None

    def test_nested_typed_dict_response_preserves_title_property(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Wireframe], base_url="/api")
        operation = result["paths"]["/api/cli_wireframes"]["get"]
        schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        screen_schema = schema["properties"]["screens"]["items"]

        assert screen_schema["properties"]["title"] == {"type": "string"}
        assert screen_schema["required"] == ["name", "title", "components"]
        assert set(screen_schema["required"]) <= set(screen_schema["properties"])

    def test_unannotated_return_does_not_fallback_to_string_schema(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Article], base_url="/api")
        list_op = result["paths"]["/api/cli_articles"]["get"]
        list_schema = list_op["responses"]["200"]["content"]["application/json"]["schema"]

        assert list_schema.get("type") == "array"
        assert isinstance(list_schema.get("items"), dict)
        assert list_schema["items"].get("$ref") == "#/components/schemas/Article"

        get_op = result["paths"]["/api/cli_articles/{id}"]["get"]
        get_schema = get_op["responses"]["200"]["content"]["application/json"]["schema"]
        assert get_schema.get("$ref") == "#/components/schemas/Article"

    def test_stack_subclass_inputs_emit_model_components_and_non_string_responses(self):
        from stackemic.tooling.cli import _generate_openapi

        class ArticleStack(Stack(Article)):
            __tablename__ = "cli_article_stack"

        result = _generate_openapi(StackFactory, [ArticleStack], base_url="/api")

        components = result.get("components", {}).get("schemas", {})
        assert "Article" in components

        list_op = result["paths"]["/api/cli_articles"]["get"]
        list_schema = list_op["responses"]["200"]["content"]["application/json"]["schema"]
        assert list_schema["type"] == "array"
        assert list_schema["items"].get("$ref") == "#/components/schemas/Article"
        assert list_schema.get("type") != "string"

    def test_model_return_annotation_generates_registered_schema(self):
        from stackemic.tooling.cli import _generate_openapi

        class Item(Stack(BaseModel)):
            __tablename__ = "cli_registered_item"

            name: Mapped[str] = mapped_column(String, nullable=False)

            @GET("/{id}")
            def get(self, id) -> Item:
                return Session.get(Item, id)

        result = _generate_openapi(StackFactory, [Item], base_url="/api")
        schema = result["paths"]["/api/cli_registered_item/{id}"]["get"]["responses"]["200"][
            "content"
        ]["application/json"]["schema"]

        assert schema == {"$ref": "#/components/schemas/Item"}
        assert result["components"]["schemas"]["Item"]["properties"]["name"] == {"type": "string"}
        assert "x-stackemic-unsupported-annotation" not in json.dumps(result)

    def test_model_list_return_annotation_generates_array_item_schema(self):
        from stackemic.tooling.cli import _generate_openapi

        class Item(Stack(BaseModel)):
            __tablename__ = "cli_registered_item_list"

            name: Mapped[str] = mapped_column(String, nullable=False)

            @GET("")
            def list(self) -> list[Item]:
                return Session.query(Item).all()

        result = _generate_openapi(StackFactory, [Item], base_url="/api")
        schema = result["paths"]["/api/cli_registered_item_list"]["get"]["responses"]["200"][
            "content"
        ]["application/json"]["schema"]

        assert schema == {
            "type": "array",
            "items": {"$ref": "#/components/schemas/Item"},
        }
        assert "x-stackemic-unsupported-annotation" not in json.dumps(result)

    def test_optional_and_sequence_model_returns_resolve_recursively(self):
        from stackemic.tooling.cli import _generate_openapi

        class Item(Stack(BaseModel)):
            __tablename__ = "cli_registered_item_containers"

            name: Mapped[str] = mapped_column(String, nullable=False)

            @GET("maybe/{id}")
            def maybe(self, id) -> Item | None:
                return Session.get(Item, id)

            @GET("sequence")
            def sequence(self) -> Sequence[Item]:
                return Session.query(Item).all()

        result = _generate_openapi(StackFactory, [Item], base_url="/api")
        maybe = result["paths"]["/api/cli_registered_item_containers/maybe/{id}"]["get"]
        sequence = result["paths"]["/api/cli_registered_item_containers/sequence"]["get"]

        assert maybe["responses"]["200"]["content"]["application/json"]["schema"] == {
            "anyOf": [
                {"$ref": "#/components/schemas/Item"},
                {"type": "null"},
            ]
        }
        assert sequence["responses"]["200"]["content"]["application/json"]["schema"] == {
            "type": "array",
            "items": {"$ref": "#/components/schemas/Item"},
        }
        assert "x-stackemic-unsupported-annotation" not in json.dumps(result)

    def test_quoted_model_return_annotation_resolves(self):
        from stackemic.tooling.cli import _generate_openapi

        class Item(Stack(BaseModel)):
            __tablename__ = "cli_registered_item_quoted"

            name: Mapped[str] = mapped_column(String, nullable=False)

            @GET("/{id}")
            def get(self, id) -> "Item":
                return Session.get(Item, id)

        result = _generate_openapi(StackFactory, [Item], base_url="/api")
        schema = result["paths"]["/api/cli_registered_item_quoted/{id}"]["get"]["responses"]["200"][
            "content"
        ]["application/json"]["schema"]

        assert schema == {"$ref": "#/components/schemas/Item"}

    def test_cross_model_workflow_return_uses_registered_schema(self):
        from stackemic.tooling.cli import _generate_openapi

        class Item(Stack(BaseModel)):
            __tablename__ = "cli_registered_cross_item"
            id: int

            name: Mapped[str] = mapped_column(String, nullable=False)

        class ItemOps(Stack(BaseModel)):
            __tablename__ = "cli_registered_cross_item_ops"
            id: int

            @GET("item/{id}")
            def item(self, id: int) -> Item:
                return Session.get(Item, id)

        result = _generate_openapi(StackFactory, [Item, ItemOps], base_url="/api")
        schema = result["paths"]["/api/cli_registered_cross_item_ops/item/{id}"]["get"][
            "responses"
        ]["200"]["content"]["application/json"]["schema"]

        assert schema == {"$ref": "#/components/schemas/Item"}
        assert "Item" in result["components"]["schemas"]
        assert "x-stackemic-unsupported-annotation" not in json.dumps(result)

    def test_registered_model_component_preserves_field_metadata(self):
        from stackemic.tooling.cli import _generate_openapi

        class Item(Stack(BaseModel)):
            __tablename__ = "cli_registered_rich_item"
            __enums__ = {"status": ["draft", "published"]}

            slug: Mapped[str] = mapped_column(String, primary_key=True)
            status: Mapped[str] = mapped_column(String, nullable=False)
            subtitle: Mapped[str | None] = mapped_column(String, nullable=True)
            labels: Mapped[list[str]] = mapped_column(JSON, nullable=False)
            metadata: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
            published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

            @GET("/{slug}")
            def get(self, slug) -> Item:
                return Session.get(Item, slug)

        result = _generate_openapi(StackFactory, [Item], base_url="/api")
        component = result["components"]["schemas"]["Item"]

        assert component["required"] == ["slug", "status", "labels"]
        assert component["properties"]["status"] == {
            "type": "string",
            "enum": ["draft", "published"],
        }
        assert component["properties"]["subtitle"] == {
            "anyOf": [{"type": "string"}, {"type": "null"}]
        }
        assert component["properties"]["labels"] == {
            "type": "array",
            "items": {"type": "string"},
        }
        assert component["properties"]["metadata"] == {
            "anyOf": [
                {"type": "object", "additionalProperties": {"type": "string"}},
                {"type": "null"},
            ]
        }
        assert component["properties"]["published_at"] == {
            "anyOf": [
                {"type": "string", "format": "date-time"},
                {"type": "null"},
            ]
        }
        assert "id" not in component["properties"]

    def test_multiple_models(self):
        from stackemic.tooling.cli import _generate_openapi

        result = _generate_openapi(StackFactory, [Article, Comment], base_url="/api")
        paths = result.get("paths", {})
        path_keys = list(paths.keys())
        has_articles = any("article" in p for p in path_keys)
        has_comments = any("comment" in p for p in path_keys)
        assert has_articles, f"Missing article paths in {path_keys}"
        assert has_comments, f"Missing comment paths in {path_keys}"

    def test_explicit_stream_routes_do_not_emit_prefixed_duplicate_paths(self):
        from stackemic.tooling.cli import _generate_openapi

        class StreamRoutes(BaseModel):
            __tablename__ = "cli_stream_routes"

            id: int
            __route__ = "stream-routes"

            @STREAM
            @GET("stream")
            def stream(self):
                return []

            @STREAM
            @GET("chat/stream/{message_run_id}")
            def chat_stream(self, message_run_id: str):
                return {"message_run_id": message_run_id}

        result = _generate_openapi(StackFactory, [StreamRoutes], base_url="/api")
        paths = result.get("paths", {})

        assert "/api/stream-routes/stream" in paths
        assert "/api/stream-routes/chat/stream/{message_run_id}" in paths
        assert "/api/stream-routes/stream_stream" not in paths
        assert "/api/stream-routes/stream_chat_stream/{message_run_id}" not in paths


# ---------------------------------------------------------------------------
# Tests: _collect_model_catalog
# ---------------------------------------------------------------------------


class TestCollectModelCatalog:
    """_collect_model_catalog produces model metadata."""

    def test_produces_model_entries(self):
        from stackemic.tooling.cli import (
            _collect_model_catalog,
            _generate_openapi,
            generate_json_for_stack,
        )

        router = generate_json_for_stack(StackFactory, [Article])
        openapi = _generate_openapi(StackFactory, [Article], base_url="/api")
        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[Article],
            base_url="/api",
            openapi=openapi,
            router=router,
        )

        assert isinstance(catalog, (list, dict))
        if isinstance(catalog, list):
            assert len(catalog) > 0
        else:
            assert len(catalog) > 0

    def test_includes_primary_namespace_topology(self):
        from stackemic.tooling.cli import (
            _collect_model_catalog,
            _generate_openapi,
            generate_json_for_stack,
        )

        # Ensure Stack composition registers model namespaces on the primary.
        StackFactory(Article, Comment)

        router = generate_json_for_stack(StackFactory, [Article, Comment])
        openapi = _generate_openapi(StackFactory, [Article, Comment], base_url="/api")
        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[Article, Comment],
            base_url="/api",
            openapi=openapi,
            router=router,
        )

        article_id = f"{Article.__module__}:{Article.__name__}"
        comment_id = f"{Comment.__module__}:{Comment.__name__}"
        article_entry = catalog[article_id]
        namespaces = article_entry.get("namespaces")

        assert isinstance(namespaces, dict)
        assert namespaces.get("comment") == comment_id
        assert article_entry["kind"] == "model"
        assert catalog[comment_id]["kind"] == "model"

    def test_collect_model_catalog_rejects_malformed_method_metadata(self, monkeypatch):
        from stackemic.tooling.cli import _collect_model_catalog

        baseline_config = Article.get_config()
        malformed = dict(baseline_config)
        malformed["http_methods"] = {"list": ["bad"]}

        monkeypatch.setattr(
            Article,
            "get_config",
            classmethod(lambda cls: dict(malformed)),
        )

        with pytest.raises(RuntimeError, match="invalid method metadata for list"):
            _collect_model_catalog(
                StackFactory,
                mapping_targets=[Article],
                base_url="/api",
                openapi={},
                router={},
            )

    def test_collect_model_catalog_includes_routes_from_stack_as_table_bases(self):
        from stackemic import Stack
        from stackemic.tooling.cli import (
            _collect_model_catalog,
            _generate_openapi,
        )

        class BaseStackModel(BaseModel):
            __tablename__ = "cli_base_stack_models"

            id: int

            @GET("status")
            def status(self):
                return {"ok": True}

            @GET("items/{item_id}")
            def item(self, item_id: int):
                return {"item_id": item_id}

        class WrappedStack(Stack(BaseStackModel)):
            __route__ = "wrapped"

            @GET("summary")
            def summary(self):
                return {"ready": True}

        # Generate router metadata directly from the OpenAPI path to avoid
        # older config-graph branches that are not needed for this regression.
        router = {}
        openapi = _generate_openapi(StackFactory, [WrappedStack], base_url="/api")
        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[WrappedStack],
            base_url="/api",
            openapi=openapi,
            router=router,
        )

        model_id = f"{WrappedStack.__module__}:{WrappedStack.__name__}"
        routes = catalog[model_id]["routes"]

        assert "status" in routes
        assert "item" in routes
        assert "summary" in routes
        assert routes["status"]["path"] == "/cli_base_stack_models/status"
        assert routes["item"]["path"] == "/cli_base_stack_models/items/{item_id}"
        assert routes["summary"]["path"] == "/wrapped/summary"

    def test_model_catalog_includes_model_level_docstrings(self):
        from stackemic.tooling.cli import (
            _collect_model_catalog,
            _generate_openapi,
        )

        class DocumentedModel(BaseModel):
            """Catalog model docs.

            Model-level description.
            """

            __tablename__ = "cli_documented_models"
            id: int

            def get(self):
                """Get one item."""
                return []

            @GET("/list")
            def list(self):
                return []

        openapi = _generate_openapi(StackFactory, [DocumentedModel], base_url="/api")
        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[DocumentedModel],
            base_url="/api",
            openapi=openapi,
            router={},
        )
        model_id = f"{DocumentedModel.__module__}:{DocumentedModel.__name__}"
        entry = catalog[model_id]

        assert entry["summary"] == "Catalog model docs."
        assert entry["description"] == "Model-level description."
        assert isinstance(entry["routes"]["get"]["doc"], dict)
        assert entry["routes"]["get"]["doc"]["summary"] == "Get one item."
        assert entry["routes"]["get"]["doc"]["description"] == ""

    def test_stack_catalog_includes_stack_level_docstrings(self):
        from stackemic.tooling.cli import (
            _collect_model_catalog,
        )

        class StackPrimary(BaseModel):
            __tablename__ = "cli_stack_primary"
            id: int

            @GET("")
            def list(self):
                return []

        BaseStack = Stack(StackPrimary)

        class DocumentedStack(BaseStack):
            """Catalog stack docs.

            Stack-level description.
            """

            @GET("health")
            def health(self):
                return {}

        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[DocumentedStack],
            base_url="/api",
            openapi={},
            router={},
        )
        model_id = f"{DocumentedStack.__module__}:{DocumentedStack.__name__}"
        entry = catalog[model_id]

        assert entry["summary"] == "Catalog stack docs."
        assert entry["description"] == "Stack-level description."
        assert entry["namespaces"] == {}
        assert "health" in entry["routes"]
        assert entry["routes"]["health"]["http_method"] == "GET"
        assert entry["routes"]["health"]["path"] == "/cli_stack_primary/health"
        assert isinstance(entry["routes"]["health"]["doc"], dict)

    def test_stack_catalog_prefers_explicit_docs_magic_variable(self):
        from stackemic.tooling.cli import (
            _collect_model_catalog,
        )

        class ExplicitDocsPrimary(BaseModel):
            __tablename__ = "cli_explicit_docs_primary"
            id: int

            @GET("")
            def list(self):
                return []

        BaseStack = Stack(ExplicitDocsPrimary)

        class ExplicitDocsStack(BaseStack):
            """Ignored catalog stack docs.

            Ignored stack-level description.
            """

            __docs__ = """Explicit catalog stack docs.

            Explicit stack-level description.
            """

        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[ExplicitDocsStack],
            base_url="/api",
            openapi={},
            router={},
        )
        model_id = f"{ExplicitDocsStack.__module__}:{ExplicitDocsStack.__name__}"
        entry = catalog[model_id]

        assert entry["summary"] == "Explicit catalog stack docs."
        assert entry["description"] == "Explicit stack-level description."

    # ---------------------------------------------------------------------------
    # Tests: End-to-end artifact pipeline
    # ---------------------------------------------------------------------------


class TestEndToEndArtifacts:
    """Full pipeline: models -> router -> openapi -> catalog."""

    def test_full_pipeline(self):
        from stackemic.tooling.cli import (
            _collect_model_catalog,
            _generate_openapi,
            generate_json_for_stack,
        )

        models = [Article, Comment]

        router = generate_json_for_stack(StackFactory, models)
        assert isinstance(router, dict)

        openapi = _generate_openapi(StackFactory, models, base_url="/api")
        assert openapi.get("openapi") == "3.1.0"
        assert len(openapi.get("paths", {})) > 0

        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=models,
            base_url="/api",
            openapi=openapi,
            router=router,
        )
        assert isinstance(catalog, (list, dict))

        # All artifacts JSON-serializable
        json.dumps(router)
        json.dumps(openapi)
        json.dumps(catalog)

    def test_same_path_multi_verb_generates_both_openapi_methods(self):
        class DualVerbModel(BaseModel):
            __tablename__ = "cli_dual_verb_models"

            id: int

            @GET("")
            def list(self):
                return []

            @POST("")
            def create(self, title: str):
                return {"title": title}

        from stackemic.tooling.cli import (
            _collect_model_catalog,
            _generate_openapi,
            generate_json_for_stack,
        )

        router = generate_json_for_stack(StackFactory, [DualVerbModel])
        openapi = _generate_openapi(StackFactory, [DualVerbModel], base_url="/api")

        assert isinstance(router, dict)
        paths = openapi.get("paths", {})
        root_path = "/api/cli_dual_verb_models"
        assert root_path in paths, (
            f"Expected {root_path} in OpenAPI paths, got {list(paths.keys())}"
        )
        methods = set(paths[root_path].keys())
        assert {"get", "post"}.issubset(methods)

        catalog = _collect_model_catalog(
            StackFactory,
            mapping_targets=[DualVerbModel],
            base_url="/api",
            openapi=openapi,
            router=router,
        )

        model_id = f"{DualVerbModel.__module__}:{DualVerbModel.__name__}"
        model_entry = catalog[model_id]
        model_routes = model_entry.get("routes", {})
        assert set(model_routes.keys()) == {"list", "create"}
