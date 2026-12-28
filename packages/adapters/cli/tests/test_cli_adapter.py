from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.projection import build_cli_projection, map_endpoint_definition
from stackemic.adapters.cli.runtime import build_cli_runtime
from stackemic.adapters.cli.runtime.bundle import CliBundle
from stackemic.adapters.sdk import (
    AdapterBuildResult,
    AdapterDocumentationContext,
    ResolvedEndpointDefinition,
)
from stackemic.tooling.testing.helpers import testing_database_for


def _route_spec(
    *,
    owner: str = "items",
    method_name: str = "list_items",
    http_method: str = "GET",
    path: str = "/items",
    route_id: str = "route-1",
    doc: dict | None = None,
):
    return SimpleNamespace(
        id=route_id,
        owner=owner,
        method_name=method_name,
        http_method=http_method,
        path=path,
        options=SimpleNamespace(stream=False),
        doc=doc or {},
        type_info=SimpleNamespace(parameters={}),
    )


def _mapping(route, definition=None):
    return map_endpoint_definition(
        ResolvedEndpointDefinition(route=route, definition=definition or {})
    )


def _ctx(routes):
    class _Executor:
        async def execute(self, request):
            raise AssertionError("adapter build tests should not execute commands")

    return SimpleNamespace(
        output_name="cli",
        adapter_name="cli",
        routes=tuple(routes),
        executor=_Executor(),
        adapter_extensions={},
    )


def _documentation(ctx, mappings):
    result = build_cli_runtime(ctx, "app", mappings)
    bundle = result.target
    bundle.applications["app"] = bundle.typer_app
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={route.id: route.id for route in ctx.routes},
        runtime_origin=None,
        plugin_applications={},
    )
    return result.documentation.project(context).document


class TestProjection:
    def test_without_mappings_returns_empty(self):
        ctx = _ctx((_route_spec(),))
        assert build_cli_projection(ctx, "app").routes == ()

    def test_with_mapping_returns_exposure(self):
        route = _route_spec()
        exposures = build_cli_projection(_ctx((route,)), "app", mappings=(_mapping(route),)).routes
        assert len(exposures) == 1
        exposure = exposures[0]
        assert exposure.transport == "server"
        assert exposure.visible is True
        assert exposure.kind == "command"
        assert "items list-items" in exposure.name

    def test_unselected_route_not_exposed(self):
        selected = _route_spec(route_id="r1", method_name="list")
        unselected = _route_spec(route_id="r2", method_name="create", http_method="POST")
        exposures = build_cli_projection(
            _ctx((selected, unselected)),
            "app",
            mappings=(_mapping(selected),),
        ).routes
        assert len(exposures) == 1
        assert exposures[0].route_id == "r1"

    def test_multiple_mapped_routes(self):
        r1 = _route_spec(route_id="r1", method_name="list")
        r2 = _route_spec(route_id="r2", method_name="create", http_method="POST")
        exposures = build_cli_projection(
            _ctx((r1, r2)), "app", mappings=(_mapping(r1), _mapping(r2))
        ).routes
        assert len(exposures) == 2

    def test_without_mappings_documents_empty_native_command_tree(self):
        ctx = _ctx((_route_spec(),))
        document = _documentation(ctx, ())
        assert document["status"] == "configured"
        assert document["surfaces"][0]["name"] == "app"
        assert document["entities"] == []

    def test_with_mapping_documents_native_command_and_endpoint(self):
        route = _route_spec()
        document = _documentation(_ctx((route,)), (_mapping(route),))
        assert document["status"] == "configured"
        assert len(document["entities"]) == 1
        entity = document["entities"][0]
        assert entity["origin"] == "endpoint"
        assert entity["route_id"] == "route-1"
        assert entity["kind"] == "cli.command"
        assert entity["native_contract"]["path"] == ["items", "list-items"]

    def test_documented_native_command_retains_route_identity(self):
        route = _route_spec(route_id="my-route")
        document = _documentation(_ctx((route,)), (_mapping(route),))
        entity = document["entities"][0]
        assert entity["route_id"] == "my-route"
        assert entity["id"]


class TestBuild:
    @pytest.mark.parametrize("keyword", ["app_name", "typer_app_name"])
    def test_constructor_rejects_retired_keywords(self, keyword):
        with pytest.raises(TypeError):
            TyperAdapter(**{keyword: "old"})

    def test_returns_bundle(self):
        adapter = TyperAdapter()
        route = _route_spec()
        ctx = _ctx((route,))
        ctx.bindings = SimpleNamespace(owner_app=SimpleNamespace(name="test-app"))
        result = adapter.build(ctx)
        assert isinstance(result, AdapterBuildResult)
        bundle = result.target
        assert isinstance(bundle, CliBundle)
        assert bundle.app_name == "test-app"
        assert bundle.typer_app_name == "test-app"
        assert result.runtime_exports["cli"] is bundle
        assert result.runtime_exports["typer"]._bundle is bundle

    def test_bundle_contains_routes(self):
        adapter = TyperAdapter()
        routes = (
            _route_spec(route_id="r1"),
            _route_spec(route_id="r2"),
        )
        ctx = _ctx(routes)
        bundle = adapter.build(ctx).target
        assert len(bundle.routes) == 2

    def test_bootstrap_build_publishes_no_managed_commands(self):
        adapter = TyperAdapter()
        route = _route_spec()
        bundle = adapter.build(_ctx((route,))).target

        assert bundle.mappings == ()
        assert bundle.typer_app.registered_commands == []
        assert bundle.typer_app.registered_groups == []

    def test_adapter_output_option_does_not_collide_with_endpoint_output_format(self):
        class Items(Stack(BaseModel)):
            __tablename__ = "cli_adapter_output_format_items"

            @GET("", auth=False)
            def list_items(self, output_format: str = "json") -> dict[str, str]:
                return {"format": output_format}

        app = Stackemic(
            "cli-adapter-output-format",
            stacks=[Items],
            database=testing_database_for([Items]),
            adapters=[TyperAdapter()],
        )
        cli_app = app.typer.application()
        group = next(iter(cli_app.registered_groups)).typer_instance
        callback = next(iter(group.registered_commands)).callback
        signature = inspect.signature(callback)

        assert "output_format" in signature.parameters
        renderer_parameters = [
            name
            for name, parameter in signature.parameters.items()
            if getattr(parameter.default, "param_decls", ()) == ("--output",)
        ]
        assert len(renderer_parameters) == 1
        assert renderer_parameters[0] != "output_format"
