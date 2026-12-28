"""FastMCP runtime construction."""

from __future__ import annotations

from stackemic.adapters.sdk import (
    AdapterBuildResult,
    AdapterContext,
    AdapterMount,
    AdapterProjection,
    AdapterRuntimeMount,
    AdapterSurface,
)

# The server stack imports request helpers, which import this package for runtime.state.
# Loading it here would make that request import cycle through the package __init__.


def build_fastmcp_runtime(
    ctx: AdapterContext,
    projection: AdapterProjection,
) -> AdapterBuildResult:
    """Build FastMCP servers, mounts, clients, and stored projection."""

    from ..documentation import create_documentation
    from .entrypoints import FastMCPEntrypointRegistry
    from .servers import build_fastmcp_bundle

    bundle = build_fastmcp_bundle(ctx)
    entrypoints = FastMCPEntrypointRegistry(ctx, bundle)
    return AdapterBuildResult(
        target=bundle,
        documentation=create_documentation(ctx, bundle),
        mounts=tuple(
            AdapterMount(
                path=mount.path,
                app=mount.app,
                metadata={
                    "client": mount.client,
                    "transport": mount.transport,
                    "server": mount.server,
                },
            )
            for mount in bundle.mounts
        ),
        runtime_mounts=tuple(
            AdapterRuntimeMount(
                path=runtime_mount.path,
                app=runtime_mount.app,
                metadata={
                    "server": runtime_mount.server,
                    "installed_auth": runtime_mount.installed_auth,
                },
                credential=runtime_mount.credential,
            )
            for runtime_mount in bundle.runtime_mounts
        ),
        runtime_exports=(
            {"mcp": bundle.clients, "fastmcp": entrypoints}
            if bundle.clients is not None
            else {"fastmcp": entrypoints}
        ),
        metadata=bundle.metadata,
        projection=projection,
        surfaces=(
            AdapterSurface(
                target=bundle.clients,
                kind="server",
                metadata={
                    "servers": tuple(bundle.servers.keys()) if bundle.servers else (),
                },
            ),
        ),
    )


__all__ = [
    "build_fastmcp_runtime",
]
