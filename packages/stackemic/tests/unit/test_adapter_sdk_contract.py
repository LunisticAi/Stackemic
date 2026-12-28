import sys
from dataclasses import FrozenInstanceError
from types import ModuleType, SimpleNamespace

import pytest
from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterOutput,
    AdapterProjection,
    AdapterRouteExposure,
    ExecutionRequest,
    ExecutionResult,
    TransportInputError,
    extract_vector_metadata,
)
from stackemic.adapters.sdk.documentation import AdapterDocumentationError
from stackemic.core.contracts.config import ConfigGraph, ModelSpec, RouteSpec
from stackemic.runtime.devtools.devtools_view import compile_devtools_view
from stackemic.vectors import Vector, VectorModel

from packages.stackemic.tests.conftest import make_test_documentation_contribution


class FakeAdapter(Adapter):
    name = "fake"
    output_kind = "asgi"

    def build(self, ctx):
        return AdapterBuildResult(
            target={"ctx": ctx},
            documentation=make_test_documentation_contribution(ctx.output_name, ctx.adapter_name),
        )


class SDKVectorArticle(VectorModel):
    __tablename__ = "articles"

    embedding: Vector[3]


class SDKVectorArticleChunk(VectorModel):
    __tablename__ = "{main}_chunks"
    __source__ = "Article"
    __source_ids__ = ["article_id"]

    article_id: str
    embedding: Vector[8]


def test_adapter_is_nominal_runtime_base_class() -> None:
    assert isinstance(FakeAdapter(), Adapter)


def test_adapter_requires_build() -> None:
    with pytest.raises(TypeError):
        Adapter()  # type: ignore[abstract]


def test_adapter_prepare_response_defaults_to_none() -> None:
    assert FakeAdapter().prepare_response(object()) is None


def test_adapter_build_result_carries_immutable_projection() -> None:
    exposure = AdapterRouteExposure(
        route_id="route-1",
        output_name="fake",
        adapter_name="fake",
        surface_name="default",
        transport="http",
        visible=True,
        name="Fake.list",
    )
    projection = AdapterProjection(routes=(exposure,))
    result = AdapterBuildResult(
        target=object(),
        projection=projection,
        documentation=make_test_documentation_contribution("fake", "fake"),
    )

    assert result.projection is projection
    with pytest.raises(FrozenInstanceError):
        projection.routes = ()  # type: ignore[misc]


def test_execution_dataclasses_construct() -> None:
    spec = RouteSpec(
        id="x:GET:/x",
        owner="X",
        path="/x",
        http_method="GET",
        method_name="list",
    )
    request = ExecutionRequest(route_spec=spec, payload={"a": 1}, headers={"x": "y"})
    result = ExecutionResult(status=200, data={"ok": True}, headers={"h": "v"})
    assert request.route_spec.id == "x:GET:/x"
    assert request.payload["a"] == 1
    assert result.status == 200
    assert result.headers["h"] == "v"


def test_transport_input_error_fields() -> None:
    error = TransportInputError(413, "payload_too_large", "too big", headers={"Retry-After": "1"})
    assert error.status == 413
    assert error.code == "payload_too_large"
    assert error.message == "too big"
    assert error.headers["Retry-After"] == "1"


def test_sdk_extracts_vector_metadata_from_route_handler_globals() -> None:
    def search(self):
        return None

    graph = ConfigGraph(defer_hash=True)
    graph.add_model(ModelSpec(name="SDKVectorArticle", tablename="articles"))
    graph.add_route(
        RouteSpec(
            id="SDKVectorArticle:GET:/articles/search",
            owner="SDKVectorArticle",
            path="/articles/search",
            http_method="GET",
            method_name="search",
            handler=search,
        )
    )

    metadata = extract_vector_metadata(
        graph,
        backend=object(),
        backend_configs={"lancedb": {"uri": "memory://"}},
    )

    assert len(metadata) == 1
    assert metadata[0].model_name == "SDKVectorArticle"
    assert metadata[0].provider == "lancedb"
    assert metadata[0].indexes == ("articles",)
    assert metadata[0].table_name == "articles"
    assert metadata[0].field == "embedding"
    assert metadata[0].dimension == 3
    assert metadata[0].embedding_name is None
    assert metadata[0].readiness == "ready"


def test_sdk_extracts_vector_metadata_with_source_template() -> None:
    graph = ConfigGraph(defer_hash=True)
    graph.add_model(ModelSpec(name="Article", tablename="articles"))
    graph.add_model(ModelSpec(name="SDKVectorArticleChunk", tablename="{main}_chunks"))

    metadata = extract_vector_metadata(graph, backend_configs={"lancedb": {}})

    assert len(metadata) == 1
    assert metadata[0].source_model == "Article"
    assert metadata[0].table_name == "articles_chunks"
    assert metadata[0].indexes == ("articles_chunks",)
    assert metadata[0].readiness == "configured"


def test_sdk_extracts_vector_metadata_from_model_spec_vector_config() -> None:
    graph = ConfigGraph(defer_hash=True)
    graph.add_model(ModelSpec(name="Document", tablename="documents"))
    graph.add_model(
        ModelSpec(
            name="DocChunk",
            tablename="docs_chunks",
            vector={
                "source": "Document",
                "tablename": "docs_chunks",
                "embedding": {
                    "name": "semantic",
                    "field": "embedding",
                    "dimension": 384,
                },
                "source_ids": ["document_id"],
            },
        )
    )

    metadata = extract_vector_metadata(graph, backend_configs={"lancedb": {}})

    assert len(metadata) == 1
    assert metadata[0].model_name == "DocChunk"
    assert metadata[0].provider == "lancedb"
    assert metadata[0].table_name == "docs_chunks"
    assert metadata[0].indexes == ("docs_chunks",)
    assert metadata[0].field == "embedding"
    assert metadata[0].dimension == 384
    assert metadata[0].embedding_name == "semantic"
    assert metadata[0].source_model == "Document"
    assert metadata[0].readiness == "configured"


def test_sdk_vector_discovery_does_not_invoke_lazy_module_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lazy_module = ModuleType("stackemic_test_lazy_module")

    def fail_lazy_import(name: str) -> None:
        raise AssertionError(f"unexpected lazy import: {name}")

    lazy_module.__getattr__ = fail_lazy_import  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, lazy_module.__name__, lazy_module)
    graph = ConfigGraph(defer_hash=True)
    graph.add_model(ModelSpec(name="MissingVectorModel", tablename="missing"))

    assert extract_vector_metadata(graph) == ()


def test_sdk_resolves_vector_model_spec_table_template() -> None:
    graph = ConfigGraph(defer_hash=True)
    graph.add_model(ModelSpec(name="Document", tablename="documents"))
    graph.add_model(
        ModelSpec(
            name="DocChunk",
            tablename="{main}_chunks",
            vector={
                "source": "Document",
                "tablename": "{main}_chunks",
                "embedding": {"field": "embedding", "dimension": 384},
            },
        )
    )

    metadata = extract_vector_metadata(graph, backend_configs={"lancedb": {}})

    assert len(metadata) == 1
    assert metadata[0].table_name == "documents_chunks"
    assert metadata[0].indexes == ("documents_chunks",)


def test_adapter_context_defaults_to_empty_vector_metadata() -> None:
    fields = {field.name for field in AdapterContext.__dataclass_fields__.values()}
    assert "vectors" in fields


def test_devtools_compile_requires_runtime_topology_argument() -> None:
    with pytest.raises(TypeError):
        compile_devtools_view({})


def _empty_adapter_document(output_name: str, adapter_name: str) -> dict:
    return {
        "version": 1,
        "output_name": output_name,
        "adapter_name": adapter_name,
        "title": "Test adapter",
        "description": "Explicit test documentation.",
        "status": "configured",
        "catalog_scope": "managed",
        "packages": [],
        "requirements": [],
        "surfaces": [],
        "entities": [],
    }


def test_adapter_build_result_requires_documentation_contribution() -> None:
    with pytest.raises(TypeError):
        AdapterBuildResult(target=object())  # type: ignore[call-arg]


def test_adapter_output_requires_documentation_contribution() -> None:
    with pytest.raises(TypeError):
        AdapterOutput(
            name="fake",
            adapter_name="fake",
            kind="asgi",
            target=object(),
            context=object(),
            is_primary=True,
        )  # type: ignore[call-arg]


def test_route_exposure_requires_named_surface() -> None:
    with pytest.raises(TypeError):
        AdapterRouteExposure(
            route_id="route-1",
            output_name="fake",
            adapter_name="fake",
            transport="http",
            visible=True,
        )  # type: ignore[call-arg]


def test_projection_rejects_dictionary_exposure_substitutes() -> None:
    from stackemic.adapters.sdk import validate_adapter_projection

    with pytest.raises(TypeError, match="AdapterRouteExposure"):
        validate_adapter_projection(AdapterProjection(routes=({},)))


def test_documentation_materializer_projects_once_per_output_and_keeps_plugin_snapshot() -> None:
    from stackemic.adapters.sdk.documentation import (
        AdapterDocumentationContribution,
        AdapterDocumentationResult,
    )
    from stackemic.runtime.devtools.adapter_documentation import materialize_adapter_documentation

    calls = {"alpha": 0, "beta": 0}
    outputs = {}
    for name in calls:

        def project(context, *, output_name=name):
            calls[output_name] += 1
            safe_application = context.plugin_applications["scope:plugin"]
            assert set(safe_application) == {"id", "name", "scope"}
            assert safe_application["name"] == "Plugin"
            assert safe_application["scope"]["id"] == "app"
            return AdapterDocumentationResult(
                document=_empty_adapter_document(output_name, output_name)
            )

        outputs[name] = SimpleNamespace(
            name=name,
            adapter_name=name,
            documentation=AdapterDocumentationContribution(project=project),
        )
    plugin_application = {
        "id": "scope:plugin",
        "name": "Plugin",
        "scope": {"kind": "application", "id": "app"},
        "applications": ["app"],
    }
    describe_calls = []
    instance = SimpleNamespace(
        outputs=outputs,
        config=SimpleNamespace(iter_routes=lambda: ()),
        _plugin_manager=SimpleNamespace(
            describe_applications=lambda: describe_calls.append(True) or (plugin_application,)
        ),
    )

    documents, additional_exposures, plugin_snapshot = materialize_adapter_documentation(
        instance, artifacts={"version": 3}, openapi={}, runtime_origin="https://runtime.test"
    )

    assert calls == {"alpha": 1, "beta": 1}
    assert describe_calls == [True]
    assert set(documents) == {"alpha", "beta"}
    assert additional_exposures == {"alpha": (), "beta": ()}
    assert plugin_snapshot == (plugin_application,)


def test_documentation_materializer_wraps_projector_failure_without_rejected_value() -> None:
    from stackemic.adapters.sdk.documentation import AdapterDocumentationContribution
    from stackemic.runtime.devtools.adapter_documentation import materialize_adapter_documentation

    original = RuntimeError("private projector detail")
    output = SimpleNamespace(
        name="broken",
        adapter_name="broken",
        documentation=AdapterDocumentationContribution(
            project=lambda _context: (_ for _ in ()).throw(original)
        ),
    )
    instance = SimpleNamespace(
        outputs={"broken": output},
        config=SimpleNamespace(iter_routes=lambda: ()),
        _plugin_manager=SimpleNamespace(describe_applications=lambda: ()),
    )

    with pytest.raises(AdapterDocumentationError) as exc_info:
        materialize_adapter_documentation(instance, artifacts={"version": 3}, openapi={})

    assert getattr(exc_info.value, "code", None) == "ADAPTER_DOCUMENTATION_PROJECTION_FAILED"
    assert "private projector detail" not in str(exc_info.value)
    assert exc_info.value.__cause__ is original
