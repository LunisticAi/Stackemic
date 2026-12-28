"""Browser WebMCP client-surface adapter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, cast

from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterContext,
    AdapterLauncher,
    AdapterProjection,
    FactoryRefreshChange,
    PreparedAdapterRefresh,
    register_adapter_application,
    resolve_endpoint_definitions,
)
from stackemic.plugins.sdk.client_surfaces import ClientSurfaceContribution

from .artifacts import validate_webmcp_artifact
from .documentation import create_documentation
from .projection import project_webmcp_surfaces, select_webmcp_surfaces

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_surface_name(value: str) -> None:
    if not isinstance(value, str) or not value or _SAFE.fullmatch(value) is None:
        raise ValueError("WebMCP surface name must be a non-empty WebMCP-safe identifier.")


@dataclass(frozen=True)
class WebMCPSurface:
    name: str
    route_ids: tuple[str, ...]
    overrides: Mapping[str, Mapping[str, Any]]
    namespace: str | None = None


class WebMCPSurfaces:
    def __init__(self, ctx: AdapterContext) -> None:
        self._ctx = ctx
        self._surfaces: dict[str, WebMCPSurface] = {}
        self._definitions: dict[
            str, tuple[Any, Mapping[str, dict[str, Any]] | None, str | None]
        ] = {}

    def surface(
        self,
        name: str = "default",
        endpoints: Any = None,
        *,
        extend: Mapping[str, dict[str, Any]] | None = None,
        namespace: str | None = None,
    ) -> WebMCPSurface:
        owner = self._ctx.bindings.owner_app
        if getattr(getattr(owner, "runtime_state", None), "lifespan_active", False):
            raise RuntimeError("WebMCP surfaces must be defined before serving starts.")
        _validate_surface_name(name)
        if namespace is not None:
            _validate_surface_name(namespace)
        if name in self._surfaces:
            raise ValueError(f"WebMCP surface {name!r} is already defined.")
        primary = getattr(owner, "outputs", {}).get(getattr(owner, "primary_adapter_name", ""))
        if primary is None or primary.metadata.get("internal"):
            raise ValueError("WebMCP browser tools require an HTTP adapter with model routes.")
        surface = self._resolve_surface(self._ctx, name, endpoints, extend, namespace)
        register_adapter_application(
            owner=owner,
            output_name=self._ctx.output_name,
            adapter_name="webmcp",
            interface_name="webmcp",
            surface_name=name,
            target=surface,
            launcher=AdapterLauncher(kind="client"),
            projection=AdapterProjection(),
        )
        self._surfaces[name] = surface
        self._definitions[name] = (endpoints, extend, namespace)
        return surface

    def _resolve_surface(
        self,
        ctx: AdapterContext,
        name: str,
        endpoints: Any,
        extend: Mapping[str, dict[str, Any]] | None,
        namespace: str | None,
    ) -> WebMCPSurface:
        definitions = resolve_endpoint_definitions(
            ctx,
            [] if endpoints is None else endpoints,
            extend=extend,
            interface="webmcp",
            surface_name=name,
        )
        overrides: dict[str, Mapping[str, Any]] = {}
        for definition in definitions:
            unsupported = set(definition.definition) - {
                "name",
                "summary",
                "description",
                "enabled",
            }
            if unsupported:
                raise TypeError(
                    f"WebMCP surface {name!r} endpoint {definition.route.id!r} has unsupported option {sorted(unsupported)[0]!r}."
                )
            chosen = definition.definition
            if "name" in chosen:
                tool_name = chosen["name"]
                if (
                    not isinstance(tool_name, str)
                    or not 1 <= len(tool_name) <= 128
                    or _SAFE.fullmatch(tool_name) is None
                ):
                    raise ValueError(
                        f"WebMCP surface {name!r} endpoint {definition.route.id!r} has invalid tool name."
                    )
            if "summary" in chosen and not isinstance(chosen["summary"], str):
                raise ValueError(
                    f"WebMCP surface {name!r} endpoint {definition.route.id!r} has invalid summary."
                )
            if "description" in chosen and (
                not isinstance(chosen["description"], str) or not chosen["description"]
            ):
                raise ValueError(
                    f"WebMCP surface {name!r} endpoint {definition.route.id!r} has invalid description."
                )
            if "enabled" in chosen and not isinstance(chosen["enabled"], bool):
                raise ValueError(
                    f"WebMCP surface {name!r} endpoint {definition.route.id!r} has invalid enabled value."
                )
            overrides[definition.route.id] = chosen
        return WebMCPSurface(
            name=name,
            route_ids=tuple(overrides),
            overrides=overrides,
            namespace=namespace,
        )

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        replacements = {
            name: self._resolve_surface(ctx, name, *definition)
            for name, definition in self._definitions.items()
        }
        return _WebMCPRefresh(self, replacements, ctx)

    def client_surfaces(self) -> tuple[ClientSurfaceContribution, ...]:
        if not self._surfaces:
            return ()
        return (
            ClientSurfaceContribution(
                name="webmcp",
                version=1,
                specs=tuple(self._surfaces.values()),
                project=project_webmcp_surfaces,
                select=select_webmcp_surfaces,
                validate=validate_webmcp_artifact,
            ),
        )


class _WebMCPRefresh:
    """Re-resolves every stored surface while each surface object keeps its identity."""

    def __init__(
        self,
        registry: WebMCPSurfaces,
        replacements: dict[str, WebMCPSurface],
        ctx: AdapterContext,
    ) -> None:
        self._registry = registry
        self._replacements = replacements
        self._ctx = ctx

    def commit(self) -> None:
        for name, replacement in self._replacements.items():
            surface = self._registry._surfaces[name]
            object.__setattr__(surface, "route_ids", replacement.route_ids)
            object.__setattr__(surface, "overrides", replacement.overrides)
        self._registry._ctx = self._ctx

    async def announce(self) -> None:
        return None

    def discard(self) -> None:
        return None


class WebMCPAdapter(Adapter):
    name = "webmcp"
    output_kind = "client"
    interface_name = "webmcp"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        registry = WebMCPSurfaces(ctx)
        return AdapterBuildResult(
            target=registry,
            documentation=create_documentation(ctx, registry),
            client_surfaces=registry.client_surfaces,
            runtime_exports={"webmcp": registry},
        )

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        owner = cast(Any, ctx.bindings.owner_app)
        registry = owner.outputs[ctx.output_name].target
        refresh: PreparedAdapterRefresh = registry.prepare_refresh(ctx, change)
        return refresh


__all__ = ["WebMCPAdapter", "WebMCPSurface", "WebMCPSurfaces"]
