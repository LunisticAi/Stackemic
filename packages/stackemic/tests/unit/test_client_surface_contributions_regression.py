from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.plugins.manager import PluginManager
from stackemic.plugins.sdk import PluginContribution, PluginScope
from stackemic.plugins.sdk.client_surfaces import (
    ClientSurfaceContribution,
    endpoint_id_for_route,
)


def _project(_context, specs):
    return {"version": 1, "scopes": list(specs)}


def _other_project(_context, specs):
    return {"version": 1, "other_scopes": list(specs)}


def _validate(_payload, _endpoints):
    return None


def _select(payload, _endpoint_ids):
    return payload


def _other_select(_payload, _endpoint_ids):
    return None


class _SurfacePlugin:
    name = "surface-selector"

    def __init__(self, *, version=1, project=_project, select=_select):
        self.version = version
        self.project = project
        self.select = select

    def build(self, ctx):
        return PluginContribution(
            client_surfaces=(
                ClientSurfaceContribution(
                    name="example",
                    version=self.version,
                    specs=(ctx.scope.id,),
                    project=self.project,
                    validate=_validate,
                    select=self.select,
                ),
            )
        )


def _build_manager(*plugins):
    manager = PluginManager(plugins)
    manager.build(
        SimpleNamespace(adapters={"starlette": object()}),
        database_backend="sqlite",
        base_model=object,
        project_key="example",
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    return manager


def _stack(name):
    return PluginScope(kind="stack", id=name, name=name, stack_name=name)


def test_no_client_surface_is_discovered_without_configured_plugins():
    assert _build_manager().client_surfaces() == ()


def test_matching_contributions_merge_scoped_specs_in_declared_order():
    manager = _build_manager(
        (_stack("orders"), _SurfacePlugin()),
        (_stack("users"), _SurfacePlugin()),
    )

    contributions = manager.client_surfaces()

    assert len(contributions) == 1
    assert contributions[0].name == "example"
    assert contributions[0].specs == ("orders", "users")
    assert contributions[0].project is _project
    assert contributions[0].validate is _validate
    assert contributions[0].select is _select


def test_repeated_reads_do_not_duplicate_scoped_contributions():
    manager = _build_manager((_stack("orders"), _SurfacePlugin()))

    assert manager.client_surfaces()[0].specs == ("orders",)
    assert manager.client_surfaces()[0].specs == ("orders",)


def test_different_projection_owners_cannot_overwrite_the_same_namespace():
    with pytest.raises((TypeError, ValueError), match="example"):
        manager = _build_manager(
            (_stack("orders"), _SurfacePlugin()),
            (_stack("users"), _SurfacePlugin(project=_other_project)),
        )
        manager.client_surfaces()


def test_different_select_owners_cannot_merge_the_same_namespace():
    with pytest.raises(ValueError, match="select callbacks differ"):
        manager = _build_manager(
            (_stack("orders"), _SurfacePlugin()),
            (_stack("users"), _SurfacePlugin(select=_other_select)),
        )
        manager.client_surfaces()


def test_select_must_be_callable_when_given():
    with pytest.raises(TypeError, match="select"):
        ClientSurfaceContribution(
            name="example",
            version=1,
            specs=(),
            project=_project,
            validate=_validate,
            select="not callable",
        )


def test_conflicting_versions_cannot_merge_the_same_namespace():
    with pytest.raises((TypeError, ValueError), match="example"):
        manager = _build_manager(
            (_stack("orders"), _SurfacePlugin()),
            (_stack("users"), _SurfacePlugin(version=2)),
        )
        manager.client_surfaces()


@pytest.mark.parametrize("version", [True, False, 0, -1, "1", 1.5])
def test_surface_versions_are_positive_integers_not_coercible_values(version):
    with pytest.raises((TypeError, ValueError)):
        ClientSurfaceContribution(
            name="example",
            version=version,
            specs=(),
            project=_project,
            validate=_validate,
        )


def test_endpoint_id_for_route_candidates():
    route = SimpleNamespace(id="global:User:get:GET:/u", owner="User", method_name="get")

    assert endpoint_id_for_route(route, {"global:User:get:GET:/u": {}, "User.get": {}}) == (
        "global:User:get:GET:/u"
    )
    assert endpoint_id_for_route(route, {"User.get": {}, "User_get": {}}) == "User.get"
    assert endpoint_id_for_route(route, {"User_get": {}}) == "User_get"
    assert endpoint_id_for_route(route, {"Other.get": {}}) is None
