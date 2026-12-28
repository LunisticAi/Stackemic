"""The prepared MCP side of a Factory refresh: every named server swaps in one commit."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from fastmcp.server.providers.local_provider import LocalProvider

from ..specs import FastMCPServerSpec
from .bundle import FastMCPGeneratedClient
from .servers import explicitly_public_routes
from .sessions import McpSessionRegistry

# The attributes in which the supported FastMCP versions keep the components of a server.
_STORAGE_ATTRIBUTES = ("_components", "_by_identity")


def component_storage(components: Iterable[Any]) -> dict[str, Any]:
    """Build the complete component storage of one server, without touching the server.

    FastMCP 4.2.11 finds a component by name in its own index. FastMCP fills a separate
    provider here, so each index that this version keeps agrees with the components.
    """

    staged = LocalProvider(on_duplicate="error")
    for component in components:
        staged._add_component(component)
    return {name: getattr(staged, name) for name in _STORAGE_ATTRIBUTES if hasattr(staged, name)}


@dataclass(frozen=True)
class ServerRefresh:
    """Everything one server needs to move to the new revision."""

    name: str
    server: Any
    sessions: McpSessionRegistry
    components: tuple[Any, ...]
    storage: Mapping[str, Any]
    changed: Mapping[str, bool]
    spec: FastMCPServerSpec
    mappings: tuple[Any, ...]
    installed_auth: str
    instructions_explicit: bool
    rows: tuple[Any, ...]
    infrastructure: Any


class McpRefresh:
    """Swaps the components of every named server with plain assignments."""

    def __init__(self, registry: Any, ctx: Any, servers: Mapping[str, ServerRefresh]) -> None:
        self._registry = registry
        self._ctx = ctx
        self._servers = dict(servers)

    def commit(self) -> None:
        registry = self._registry
        bundle = registry._bundle
        metadata = dict(bundle.metadata)
        metadata_servers = dict(metadata.get("servers") or {})
        for name, refresh in self._servers.items():
            server = refresh.server
            for attribute, value in refresh.storage.items():
                setattr(server._local_provider, attribute, value)
            # Input schemas of the previous revision; the next listing fills them again.
            getattr(server, "_wire_input_schemas", {}).clear()
            if not refresh.instructions_explicit:
                server.instructions = refresh.spec.instructions
            previous = bundle.generated_clients[name]
            registry._mappings[name] = refresh.mappings
            bundle.managed_components[name] = refresh.components
            bundle.generated_clients[name] = FastMCPGeneratedClient(
                name=previous.name,
                server=previous.server,
                auth=previous.auth,
                installed_auth=refresh.installed_auth,
                routes=tuple(mapping.route_spec.id for mapping in refresh.mappings),
                transports=previous.transports,
            )
            metadata_servers[name] = {
                **metadata_servers[name],
                "installed_auth": refresh.installed_auth,
                "instructions": refresh.spec.instructions,
                "routes": [
                    mapping.route_spec.id for mapping in refresh.mappings if mapping.enabled
                ],
                "public_routes": explicitly_public_routes(refresh.mappings),
                "infrastructure": (
                    [] if refresh.infrastructure is None else [refresh.infrastructure]
                ),
            }
            registry._install_projection_rows(name, refresh.rows)
        metadata["servers"] = metadata_servers
        object.__setattr__(bundle, "metadata", metadata)
        output_name = str(getattr(self._ctx, "output_name", "fastmcp"))
        outputs = registry._instance.outputs
        outputs[output_name] = replace(outputs[output_name], metadata=dict(metadata))
        registry._ctx = self._ctx

    async def announce(self) -> None:
        for refresh in self._servers.values():
            changed = refresh.changed
            if any(changed.values()):
                await refresh.sessions.broadcast(
                    tools=changed["tools"],
                    resources=changed["resources"],
                    prompts=changed["prompts"],
                )

    def discard(self) -> None:
        return None
