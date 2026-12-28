from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import resolve_endpoint_definitions
from stackemic.adapters.sdk.output import (
    AdapterApplication,
    AdapterBuildResult,
    AdapterLauncher,
    AdapterMount,
    AdapterOutput,
    AdapterSurface,
    register_adapter_application,
)

from packages.stackemic.tests.conftest import make_test_documentation_contribution


class TestAdapterSurfaceContract:
    def test_defaults(self):
        s = AdapterSurface(target="app")
        assert s.target == "app"
        assert s.kind == "asgi"
        assert s.metadata == {}

    def test_explicit_values(self):
        s = AdapterSurface(
            target="app",
            kind="server",
            metadata={"key": "val"},
        )
        assert s.target == "app"
        assert s.kind == "server"
        assert s.metadata == {"key": "val"}

    def test_is_frozen(self):
        s = AdapterSurface(target="a")
        with pytest.raises(FrozenInstanceError):
            s.target = "b"


class TestAdapterLauncherContract:
    def test_defaults(self):
        launcher = AdapterLauncher(kind="uvicorn")
        assert launcher.kind == "uvicorn"
        assert launcher.options == {}

    def test_explicit_values(self):
        launcher = AdapterLauncher(kind="uvicorn", options={"port": 8000})
        assert launcher.kind == "uvicorn"
        assert launcher.options == {"port": 8000}

    def test_is_frozen(self):
        launcher = AdapterLauncher(kind="x")
        with pytest.raises(FrozenInstanceError):
            launcher.kind = "y"


class TestAdapterApplicationContract:
    def test_registration_binds_native_target_to_owner_and_output_surface(self):
        target = object()
        output = AdapterOutput(
            documentation=make_test_documentation_contribution("cli", "cli"),
            name="cli",
            adapter_name="cli",
            kind="server",
            target=object(),
            context=object(),
            is_primary=False,
        )
        owner = SimpleNamespace(
            name="tracker",
            outputs={"cli": output},
            runtime_state=SimpleNamespace(lifespan_active=False),
            _application_lifespan_coordinator=object(),
        )
        launcher = AdapterLauncher(kind="typer")

        application = register_adapter_application(
            owner=owner,
            output_name="cli",
            adapter_name="cli",
            interface_name="cli",
            surface_name="tracker",
            target=target,
            launcher=launcher,
        )

        assert isinstance(application, AdapterApplication)
        assert application.identity == "tracker:cli:tracker"
        assert application.application_name == "tracker"
        assert application.adapter_name == "cli"
        assert application.interface_name == "cli"
        assert application.surface_name == "tracker"
        assert application.target is target
        assert application.owner is owner
        assert application.lifecycle is owner._application_lifespan_coordinator
        assert application.launcher is launcher
        assert application.published is True
        assert owner._adapter_applications[application.identity] is application
        assert owner.outputs["cli"].surfaces[-1].target is target
        assert owner.outputs["cli"].surfaces[-1].launcher is launcher

    def test_duplicate_registration_is_rejected_without_partial_surface(self):
        output = AdapterOutput(
            documentation=make_test_documentation_contribution("fastmcp", "fastmcp"),
            name="fastmcp",
            adapter_name="fastmcp",
            kind="server",
            target=object(),
            context=object(),
            is_primary=False,
        )
        owner = SimpleNamespace(
            name="tracker",
            outputs={"fastmcp": output},
            runtime_state=SimpleNamespace(lifespan_active=False),
        )
        arguments = {
            "owner": owner,
            "output_name": "fastmcp",
            "adapter_name": "fastmcp",
            "interface_name": "mcp",
            "surface_name": "tracker",
            "target": object(),
            "launcher": AdapterLauncher(kind="fastmcp"),
        }
        register_adapter_application(**arguments)
        before = owner.outputs["fastmcp"].surfaces

        with pytest.raises(ValueError, match="already registered"):
            register_adapter_application(**arguments)

        assert owner.outputs["fastmcp"].surfaces == before


class TestAdapterStackSelectors:
    def test_string_stack_selectors_expand_assembled_scopes_in_route_order(self):
        customer_spec = SimpleNamespace(
            id="scope-customer:Customer",
            name="Customer",
            stack_scope_id="scope-customer",
        )
        ticket_spec = SimpleNamespace(
            id="scope-ticket:Ticket",
            name="Ticket",
            stack_scope_id="scope-ticket",
        )
        ticket_reply = SimpleNamespace(
            id="ticket.reply", stack_scope_id="scope-ticket", stack_name="Ticket"
        )
        customer_get = SimpleNamespace(
            id="customer.get", stack_scope_id="scope-customer", stack_name="Customer"
        )
        ctx = SimpleNamespace(
            routes=(ticket_reply, customer_get),
            config=SimpleNamespace(
                stacks={customer_spec.id: customer_spec, ticket_spec.id: ticket_spec}
            ),
        )

        resolved = resolve_endpoint_definitions(
            ctx, endpoints=["Customer.*", "Ticket.*"], interface="cli", surface_name="test"
        )
        assert tuple(item.route for item in resolved) == (ticket_reply, customer_get)

    def test_repeated_stack_alias_selector_is_rejected(self):
        spec = SimpleNamespace(
            id="scope-ticket:Ticket",
            name="Ticket",
            stack_scope_id="scope-ticket",
        )
        route = SimpleNamespace(
            id="ticket.list",
            stack_scope_id="scope-ticket",
            stack_name="Ticket",
        )
        ctx = SimpleNamespace(
            routes=(route,),
            config=SimpleNamespace(stacks={spec.id: spec}),
        )

        with pytest.raises(ValueError, match="Repeated cli surface 'test' Stack selector"):
            resolve_endpoint_definitions(
                ctx,
                endpoints=["Ticket.*", "scope-ticket:Ticket.*"],
                interface="cli",
                surface_name="test",
            )

    def test_empty_mounted_stack_is_known_and_selects_no_routes(self):
        spec = SimpleNamespace(
            id="scope-empty:Empty",
            name="Empty",
            stack_scope_id="scope-empty",
        )
        ctx = SimpleNamespace(
            routes=(),
            config=SimpleNamespace(stacks={spec.id: spec}),
        )

        assert (
            resolve_endpoint_definitions(
                ctx, endpoints="Empty.*", interface="cli", surface_name="test"
            )
            == ()
        )

    def test_exact_stack_id_wins_over_shared_name(self):
        scope_a = SimpleNamespace(id="scope-a:Ticket", name="Ticket", stack_scope_id="scope-a")
        scope_b = SimpleNamespace(id="scope-b:Ticket", name="Ticket", stack_scope_id="scope-b")
        route_a = SimpleNamespace(id="a.list", stack_scope_id="scope-a", stack_name="Ticket")
        route_b = SimpleNamespace(id="b.list", stack_scope_id="scope-b", stack_name="Ticket")
        ctx = SimpleNamespace(
            routes=(route_b, route_a),
            config=SimpleNamespace(stacks={scope_a.id: scope_a, scope_b.id: scope_b}),
        )

        resolved = resolve_endpoint_definitions(
            ctx, endpoints="scope-a:Ticket.*", interface="cli", surface_name="test"
        )
        assert tuple(item.route for item in resolved) == (route_a,)

    def test_ambiguous_stack_name_reports_matching_ids(self):
        scope_a = SimpleNamespace(id="scope-a:Ticket", name="Ticket", stack_scope_id="scope-a")
        scope_b = SimpleNamespace(id="scope-b:Ticket", name="Ticket", stack_scope_id="scope-b")
        ctx = SimpleNamespace(
            routes=(),
            config=SimpleNamespace(stacks={scope_a.id: scope_a, scope_b.id: scope_b}),
        )

        with pytest.raises(ValueError) as excinfo:
            resolve_endpoint_definitions(
                ctx, endpoints="Ticket.*", interface="cli", surface_name="test"
            )

        message = str(excinfo.value)
        assert "scope-a:Ticket" in message
        assert "scope-b:Ticket" in message

    def test_author_class_selectors_are_rejected(self):
        class Ticket:
            _stack_scope_id = "scope-ticket"

        ctx = SimpleNamespace(routes=(), config=SimpleNamespace(stacks={}))

        with pytest.raises(TypeError, match="endpoint list entries"):
            resolve_endpoint_definitions(
                ctx, endpoints=[Ticket], interface="cli", surface_name="test"
            )


class TestAdapterBuildResultSurfacesContract:
    def test_surfaces_default_empty(self):
        r = AdapterBuildResult(
            target="app", documentation=make_test_documentation_contribution("Ticket", "Ticket")
        )
        assert r.surfaces == ()

    def test_surfaces_explicit(self):
        s = AdapterSurface(target="app", kind="asgi")
        r = AdapterBuildResult(
            target="app",
            surfaces=(s,),
            documentation=make_test_documentation_contribution("Ticket", "Ticket"),
        )
        assert len(r.surfaces) == 1
        assert r.surfaces[0] is s

    def test_backward_compatible_construct(self):
        m = AdapterMount(path="/", app="h")
        r = AdapterBuildResult(
            documentation=make_test_documentation_contribution("Ticket", "Ticket"),
            target="app",
            mounts=(m,),
            runtime_exports={"x": "y"},
            metadata={"k": "v"},
        )
        assert r.target == "app"
        assert r.mounts == (m,)
        assert r.runtime_exports == {"x": "y"}
        assert r.metadata == {"k": "v"}
        assert r.surfaces == ()


class TestAdapterOutputSurfacesContract:
    def test_surfaces_default_empty(self):
        o = AdapterOutput(
            documentation=make_test_documentation_contribution("n", "a"),
            name="n",
            adapter_name="a",
            kind="asgi",
            target="t",
            context="c",
            is_primary=True,
        )
        assert o.surfaces == ()

    def test_surfaces_explicit(self):
        s = AdapterSurface(target="app")
        o = AdapterOutput(
            documentation=make_test_documentation_contribution("n", "a"),
            name="n",
            adapter_name="a",
            kind="asgi",
            target="t",
            context="c",
            is_primary=True,
            surfaces=(s,),
        )
        assert o.surfaces == (s,)

    def test_backward_compatible_construct(self):
        m = AdapterMount(path="/", app="h")
        o = AdapterOutput(
            documentation=make_test_documentation_contribution("n", "a"),
            name="n",
            adapter_name="a",
            kind="mount",
            target="t",
            context="c",
            is_primary=False,
            mounts=(m,),
            runtime_exports={"r": "e"},
            metadata={"k": "v"},
        )
        assert o.name == "n"
        assert o.mounts == (m,)
        assert o.runtime_exports == {"r": "e"}
        assert o.metadata == {"k": "v"}
        assert o.surfaces == ()


class TestAdapterPublicationTransaction:
    def _owner(self):
        output = AdapterOutput(
            documentation=make_test_documentation_contribution("fastmcp", "fastmcp"),
            name="fastmcp",
            adapter_name="fastmcp",
            kind="server",
            target=object(),
            context=object(),
            is_primary=True,
        )
        owner = SimpleNamespace(
            name="tracker",
            outputs={"fastmcp": output},
            runtime_state=SimpleNamespace(lifespan_active=False),
        )
        owner.app = SimpleNamespace(routes=[])
        return owner

    def test_adapter_publication_transaction_restores_owner_containers_on_failure(self):
        from dataclasses import replace

        from stackemic.adapters.sdk import adapter_publication_transaction

        owner = self._owner()
        original_output = owner.outputs["fastmcp"]

        with pytest.raises(RuntimeError, match="publication failed"):
            with adapter_publication_transaction(owner):
                owner.outputs["fastmcp"] = replace(original_output, metadata={"late": 1})
                owner._adapter_applications = {"tracker:mcp:main": object()}
                raise RuntimeError("publication failed")

        assert owner.outputs["fastmcp"] is original_output
        assert not hasattr(owner, "_adapter_applications")

    def test_adapter_publication_transaction_restores_mutated_container_contents(self):
        from stackemic.adapters.sdk import adapter_publication_transaction

        owner = self._owner()
        owner._adapter_applications = {}
        owner._adapter_dynamic_mount_paths = set()
        owner._adapter_mount_lifespans = []

        with pytest.raises(RuntimeError, match="publication failed"):
            with adapter_publication_transaction(owner):
                owner._adapter_applications["tracker:mcp:main"] = object()
                owner._adapter_dynamic_mount_paths.add("/mcp/late")
                owner._adapter_mount_lifespans.append((object(), object()))
                raise RuntimeError("publication failed")

        assert owner._adapter_applications == {}
        assert owner._adapter_dynamic_mount_paths == set()
        assert owner._adapter_mount_lifespans == []

    def test_adapter_publication_transaction_restores_primary_host_route_list(self):
        from stackemic.adapters.sdk import adapter_publication_transaction

        owner = self._owner()
        existing = object()
        owner.app.routes.append(existing)
        original_routes = owner.app.routes

        with pytest.raises(RuntimeError, match="publication failed"):
            with adapter_publication_transaction(owner):
                owner.app.routes.append(SimpleNamespace(path="/mcp/late"))
                owner.app.routes = [SimpleNamespace(path="/mcp/replaced")]
                raise RuntimeError("publication failed")

        assert owner.app.routes is original_routes
        assert owner.app.routes == [existing]

    def test_adapter_publication_preserves_disabled_route_visibility(self):
        from stackemic.adapters.sdk import AdapterProjection, AdapterRouteExposure

        owner = self._owner()
        exposure = AdapterRouteExposure(
            route_id="global:User:list:GET:/user/list",
            output_name="fastmcp",
            adapter_name="fastmcp",
            surface_name="main",
            transport="server",
            visible=False,
            kind="tool",
            name="users.list",
            tags=(),
            description=None,
        )

        application = register_adapter_application(
            owner=owner,
            output_name="fastmcp",
            adapter_name="fastmcp",
            interface_name="mcp",
            surface_name="main",
            target=object(),
            launcher=AdapterLauncher(kind="fastmcp"),
            projection=AdapterProjection(routes=(exposure,)),
        )

        assert application.projection.routes[0].visible is False
        assert application.projection.routes[0].name == "users.list"
