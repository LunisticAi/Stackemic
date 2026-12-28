from __future__ import annotations

import pytest
import stackemic.adapters.fastmcp.runtime.bundle as bundle_module
from stackemic.adapters.fastmcp.runtime.bundle import (
    FastMCPBundle,
    FastMCPClientsFacade,
    FastMCPGeneratedClient,
    FastMCPTransportEndpoint,
)


def _facade(monkeypatch: pytest.MonkeyPatch) -> tuple[FastMCPClientsFacade, object]:
    class _FakeFastMCPClient:
        def __init__(self, server):
            self.server = server

    monkeypatch.setattr(bundle_module, "Client", _FakeFastMCPClient)
    server = object()
    generated = FastMCPGeneratedClient(
        name="client",
        server=server,
        auth="public",
        installed_auth="public",
        routes=("route:user:list",),
        transports={
            "in-process": FastMCPTransportEndpoint(transport="in-process"),
            "streamable-http": FastMCPTransportEndpoint(
                transport="streamable-http",
                path="/mcp/client",
                url_template="{base_url}/mcp/client",
            ),
            "stdio": FastMCPTransportEndpoint(
                transport="stdio",
                command=(
                    "stackemic-fastmcp",
                    "--app",
                    "{app_ref}",
                    "--server",
                    "client",
                ),
            ),
        },
    )
    return FastMCPClientsFacade(
        app_name="Shop App",
        generated_clients={"client": generated},
    ), server


def test_generated_client_facade_renders_persistent_runtime_surfaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facade, server = _facade(monkeypatch)
    bundle = FastMCPBundle(
        servers={"client": server},
        generated_clients=facade.generated_clients(),
        clients=facade,
    )

    assert bundle.clients is facade
    assert facade.names() == ("client",)
    assert facade.server("client") is server
    assert facade.client("client").server is server
    assert facade.url("client", base_url="http://localhost:8000") == (
        "http://localhost:8000/mcp/client"
    )
    assert facade.command("client", app_ref="shop") == (
        "stackemic-fastmcp",
        "--app",
        "shop",
        "--server",
        "client",
    )
    assert facade.config(base_url="http://localhost:8000") == {
        "mcpServers": {
            "shop-app-client": {
                "transport": "streamable-http",
                "auth": "public",
                "installed_auth": "public",
                "routes": ["route:user:list"],
                "url": "http://localhost:8000/mcp/client",
                "path": "/mcp/client",
            }
        }
    }
    assert facade.config(transport="stdio", app_ref="shop") == {
        "mcpServers": {
            "shop-app-client": {
                "transport": "stdio",
                "auth": "public",
                "installed_auth": "public",
                "routes": ["route:user:list"],
                "command": [
                    "stackemic-fastmcp",
                    "--app",
                    "shop",
                    "--server",
                    "client",
                ],
            }
        }
    }


def test_removed_adapter_singleton_options_fail_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facade, server = _facade(monkeypatch)
    with pytest.raises(TypeError, match="Unknown option"):
        FastMCPGeneratedClient(
            name="legacy",
            server=server,
            auth="public",
            installed_auth="public",
            singleton={"enabled": True},
        )
    assert not hasattr(facade, "singleton")
