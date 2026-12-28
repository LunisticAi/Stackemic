"""The prepared MCP side of a Factory refresh: every named server swaps in one commit."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..specs import FastMCPServerSpec
from .bundle import FastMCPGeneratedClient
from .servers import explicitly_public_routes
from .sessions import McpSessionRegistry


@dataclass(frozen=True)
class ServerRefresh:
    """Everything one server needs to move to the new revision."""

    name: str
    server: Any
    sessions: McpSessionRegistry
    components: tuple[Any, ...]
    local_components: Mapping[str, Any]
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
            server._local_provider._components = dict(refresh.local_components)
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
