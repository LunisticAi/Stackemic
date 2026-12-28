from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from stackemic import GET, POST, BaseModel, Stack
from stackemic.adapters.sdk import (
    InterfaceDeclaration,
    InterfaceSurfaceDeclaration,
    interface_surfaces_for,
    resolve_interface_surfaces,
)
from stackemic.core.stacks.config_builder import build_stack_config


def test_endpoint_interface_decorator_hook_is_absent() -> None:
    import stackemic.adapters.sdk as sdk

    assert not hasattr(sdk, "declare_interface")


def test_interface_declaration_is_serialized_in_route_config() -> None:
    declaration = InterfaceDeclaration(
        "cli",
        "command",
        target="default",
        name="items list",
        options={"output": "json"},
    )

    class Item(Stack(BaseModel)):
        @GET
        def list(self):
            return []

    route = replace(build_stack_config(Item).routes[0], interfaces={"cli": (declaration,)})

    assert route.interfaces["cli"] == (declaration,)
    assert route.to_dict()["interfaces"] == {
        "cli": [
            {
                "kind": "command",
                "target": "default",
                "name": "items list",
                "options": {"output": "json"},
            }
        ]
    }


def test_interface_declaration_rejects_non_json_options() -> None:
    with pytest.raises(TypeError, match="JSON-serializable"):
        InterfaceDeclaration("mcp", "tool", options={"bad": object()})


def test_mcp_targets_require_explicit_root_surfaces() -> None:
    class Surface(Stack(BaseModel)):
        @POST
        def inspect(self):
            return None

    route = replace(
        build_stack_config(Surface).routes[0],
        interfaces={"mcp": (InterfaceDeclaration("mcp", "tool", "public", "inspect"),)},
    )

    with pytest.raises(ValueError, match="requires an explicit root surface 'public'"):
        resolve_interface_surfaces((), (route,), strict_interfaces=("mcp",))


def test_mcp_targets_reject_unknown_explicit_root_surfaces() -> None:
    class Surface(Stack(BaseModel)):
        @POST
        def inspect(self):
            return None

    route = replace(
        build_stack_config(Surface).routes[0],
        interfaces={"mcp": (InterfaceDeclaration("mcp", "tool", "missing", "inspect"),)},
    )

    with pytest.raises(ValueError, match="undeclared root surface 'missing'"):
        resolve_interface_surfaces(
            (InterfaceSurfaceDeclaration("mcp", "server", "public"),),
            (route,),
            strict_interfaces=("mcp",),
        )


def test_cli_targets_form_implicit_surfaces() -> None:
    class Surface(Stack(BaseModel)):
        @GET
        def inspect(self):
            return None

    route = replace(
        build_stack_config(Surface).routes[0],
        interfaces={"cli": (InterfaceDeclaration("cli", "command", "admin", "inspect"),)},
    )
    resolved = resolve_interface_surfaces((), (route,), strict_interfaces=("mcp",))

    assert resolved["cli"][0].declaration.target == "admin"
    assert resolved["cli"][0].explicit is False


def test_interface_surface_lookup_forms_implicit_mcp_surfaces() -> None:
    class Surface(Stack(BaseModel)):
        @POST
        def inspect(self):
            return None

    route = replace(
        build_stack_config(Surface).routes[0],
        interfaces={"mcp": (InterfaceDeclaration("mcp", "tool", "client", "inspect"),)},
    )
    ctx = SimpleNamespace(config=SimpleNamespace(interface_surfaces=()), routes=(route,))

    resolved = interface_surfaces_for(ctx, "mcp")

    assert resolved[0].declaration.target == "client"
    assert resolved[0].explicit is False


def test_http_endpoint_metadata_has_no_interface_coupling() -> None:
    class Item(Stack(BaseModel)):
        @GET
        def list(self):
            return []

    assert "interfaces" not in Item.list._http_metadata
