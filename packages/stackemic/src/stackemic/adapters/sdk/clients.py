"""Named generated clients: the built-in output that selects endpoints for each client."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, ClassVar, cast

from ...core.contracts.applications import shared_class_name_hint
from .adapter import Adapter
from .context import AdapterContext
from .documentation import (
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
    validate_adapter_documentation,
)
from .endpoint_definitions import resolve_endpoint_definitions
from .endpoint_metadata import resolve_endpoint_metadata
from .endpoint_types import CommonEndpointFields, EndpointSelection
from .output import (
    AdapterBuildResult,
    AdapterLauncher,
    AdapterOutputKind,
    register_adapter_application,
)
from .projection import AdapterProjection
from .refresh import FactoryRefreshChange, PreparedAdapterRefresh

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")
# A generated client calls the HTTP route as it is: its authorization and its
# request shape belong to the server. Shared endpoints and common objects can
# carry these fields for server surfaces; a generated client ignores them there
# and refuses them only in its own extend layer.
_SERVER_ONLY_FIELDS = ("access", "arguments")
_PRESENTATION_FIELDS = ("summary", "description")


@dataclass(frozen=True)
class ClientDefinition:
    """One named generated client: the route IDs it selects and their overrides.

    ``overrides`` maps a route ID to the client fields that its definition
    sets: ``method_name`` (the formatted logical name), ``summary`` and
    ``description`` (a string or ``{"append": text}``), and ``tags``.
    """

    name: str
    route_ids: tuple[str, ...]
    overrides: Mapping[str, Mapping[str, Any]] = field(default_factory=lambda: MappingProxyType({}))


def client_method_name(logical_name: str) -> str:
    """Format a shared logical name as a generated client method name."""

    return logical_name.replace(".", "_").replace("-", "_")


class ClientDefinitions:
    """Registry behind ``api.clients``."""

    def __init__(self, ctx: AdapterContext) -> None:
        self._ctx = ctx
        self._clients: dict[str, ClientDefinition] = {}
        self._authored: dict[str, Any] = {}

    def client(
        self,
        name: str | None = None,
        endpoints: EndpointSelection[CommonEndpointFields] | None = None,
        *,
        common: Mapping[str, CommonEndpointFields] | None = None,
        extend: Mapping[str, CommonEndpointFields] | None = None,
    ) -> ClientDefinition:
        owner = self._ctx.bindings.owner_app
        if getattr(getattr(owner, "runtime_state", None), "lifespan_active", False):
            raise RuntimeError("Clients must be defined before serving starts.")
        resolved_name = self._ctx.app_name if name is None else name
        if (
            not isinstance(resolved_name, str)
            or not resolved_name
            or _SAFE.fullmatch(resolved_name) is None
        ):
            raise ValueError(
                "Client name must be a non-empty identifier of letters, digits, '.', '_' or '-'."
            )
        if resolved_name in self._clients:
            raise ValueError(f"Client {resolved_name!r} is already defined.")
        authored = (endpoints, common, extend)
        definition = self._resolve(self._ctx, resolved_name, authored)
        register_adapter_application(
            owner=owner,
            output_name=self._ctx.output_name,
            adapter_name="clients",
            interface_name="clients",
            surface_name=resolved_name,
            target=definition,
            launcher=AdapterLauncher(kind="client"),
            projection=AdapterProjection(),
        )
        self._clients[resolved_name] = definition
        self._authored[resolved_name] = authored
        return definition

    def definitions(self) -> tuple[ClientDefinition, ...]:
        return tuple(self._clients.values())

    @staticmethod
    def _resolve(
        ctx: AdapterContext, name: str, authored: tuple[Any, Any, Any]
    ) -> ClientDefinition:
        endpoints, common, extend = authored
        _reject_server_fields_in_extend(name, extend)
        resolved = resolve_endpoint_definitions(
            ctx,
            endpoints,
            common=common,
            extend=extend,
            interface="clients",
            surface_name=name,
            include_http_only_routes=True,
        )
        route_ids: list[str] = []
        overrides: dict[str, Mapping[str, Any]] = {}
        methods: dict[tuple[str, str], Any] = {}
        for item in resolved:
            route = item.route
            route_id = str(route.id)
            metadata = resolve_endpoint_metadata(
                item.definition, route, interface="clients", surface_name=name, selector=route_id
            )
            if not metadata.enabled:
                continue
            method_name = (
                client_method_name(metadata.name)
                if metadata.name is not None
                else str(route.method_name)
            )
            owner = str(route.owner)
            if (owner, method_name) in methods:
                raise ValueError(
                    f"Client {name!r} gives method {method_name!r} of {owner!r} to two endpoints: "
                    f"{methods[(owner, method_name)].id!r} and {route_id!r}."
                    f"{shared_class_name_hint(methods[(owner, method_name)], route)}"
                )
            methods[(owner, method_name)] = route
            route_ids.append(route_id)
            fields: dict[str, Any] = {}
            if metadata.name is not None:
                fields["method_name"] = method_name
            for key in _PRESENTATION_FIELDS:
                if key in item.definition:
                    fields[key] = item.definition[key]
            if "tags" in item.definition:
                fields["tags"] = tuple(
                    dict.fromkeys(tag.strip() for tag in item.definition["tags"] if tag.strip())
                )
            if fields:
                overrides[route_id] = MappingProxyType(fields)
        return ClientDefinition(
            name=name, route_ids=tuple(route_ids), overrides=MappingProxyType(overrides)
        )

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        replacements = {
            name: self._resolve(ctx, name, authored) for name, authored in self._authored.items()
        }
        return _ClientsRefresh(self, replacements, ctx)


def _reject_server_fields_in_extend(name: str, extend: Any) -> None:
    """Refuse server-only fields in the extend layer, which belongs to one client."""

    if not isinstance(extend, Mapping):
        return
    for selector, definition in extend.items():
        if not isinstance(definition, Mapping):
            continue
        for key in _SERVER_ONLY_FIELDS:
            if key in definition:
                raise TypeError(
                    f"Client {name!r} extend {selector!r}: {key!r} does not apply to a "
                    "generated client, which calls the HTTP route with its own authorization "
                    "and request shape. Set it in endpoints or common, which server surfaces share."
                )


class _ClientsRefresh:
    """Resolves every stored client again while each definition keeps its identity."""

    def __init__(
        self,
        registry: ClientDefinitions,
        replacements: dict[str, ClientDefinition],
        ctx: AdapterContext,
    ) -> None:
        self._registry = registry
        self._replacements = replacements
        self._ctx = ctx

    def commit(self) -> None:
        for name, replacement in self._replacements.items():
            current = self._registry._clients[name]
            object.__setattr__(current, "route_ids", replacement.route_ids)
            object.__setattr__(current, "overrides", replacement.overrides)
        self._registry._ctx = self._ctx

    async def announce(self) -> None:
        return None

    def discard(self) -> None:
        return None


class ClientsAdapter(Adapter):
    """Built-in output that holds the named generated clients of an application."""

    name = "clients"
    interface_name = "clients"
    output_kind: ClassVar[AdapterOutputKind] = "client"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        registry = ClientDefinitions(ctx)

        def project(_context: Any) -> AdapterDocumentationResult:
            document = {
                "version": 1,
                "output_name": ctx.output_name,
                "adapter_name": ctx.adapter_name,
                "title": "Generated clients",
                "description": "Named generated client selections; publishes no routes.",
                "status": "configured",
                "catalog_scope": "managed",
                "packages": [],
                "requirements": [],
                "surfaces": [],
                "entities": [],
            }
            return AdapterDocumentationResult(
                validate_adapter_documentation(
                    document,
                    output_name=ctx.output_name,
                    adapter_name=ctx.adapter_name,
                    route_endpoint_ids={},
                    plugin_ids={},
                )
            )

        return AdapterBuildResult(
            target=registry,
            documentation=AdapterDocumentationContribution(project),
            runtime_exports={"clients": registry},
            metadata={"internal": True, "purpose": "generated-clients"},
        )

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        owner = cast(Any, ctx.bindings.owner_app)
        registry: ClientDefinitions = owner.outputs[ctx.output_name].target
        return registry.prepare_refresh(ctx, change)


__all__ = ["ClientDefinition", "ClientDefinitions", "ClientsAdapter", "client_method_name"]
