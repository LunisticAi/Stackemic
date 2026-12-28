from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal, Mapping, cast

from fastmcp.client import Client
from stackemic.adapters.sdk import CredentialIssuer
from stackemic.plugins.sdk import ConfiguredRecord, option
from stackemic.runtime.http.public_origin import public_base_url

InstalledMCPAuth = Literal[
    "application-context",
    "runtime-capability",
    "public",
]


_PROTOCOL_MODES = {"modern": "2026-07-28", "legacy": "legacy"}


class FastMCPTransportEndpoint(ConfiguredRecord):
    transport: str
    path: str | None = None
    url_template: str | None = None
    command: tuple[str, ...] = ()


class FastMCPGeneratedClient(ConfiguredRecord):
    name: str
    server: Any
    auth: str
    installed_auth: InstalledMCPAuth
    routes: tuple[str, ...] = ()
    transports: Mapping[str, FastMCPTransportEndpoint] = cast(
        Mapping[str, FastMCPTransportEndpoint],
        option(default_factory=dict),
    )


class FastMCPMount(ConfiguredRecord):
    client: str
    transport: str
    server: str
    path: str
    app: Any


class FastMCPRuntimeMount(ConfiguredRecord):
    server: str
    installed_auth: InstalledMCPAuth
    path: str
    app: Any
    credential: CredentialIssuer | None = None


class FastMCPClientsFacade:
    def __init__(
        self,
        *,
        app_name: str,
        generated_clients: Mapping[str, FastMCPGeneratedClient],
        owner: Any = None,
    ) -> None:
        self._owner = owner
        self._app_name = str(app_name or "stackemic")
        self._generated_clients = generated_clients

    def names(self) -> tuple[str, ...]:
        return tuple(self._generated_clients.keys())

    def generated_clients(self) -> Mapping[str, FastMCPGeneratedClient]:
        return self._generated_clients

    def server(self, name: str) -> Any:
        return self._generated_client(name).server

    def client(
        self,
        name: str,
        *,
        protocol: Literal["modern", "legacy"] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Return a FastMCP client for one server.

        `protocol="modern"` pins the 2026-07-28 protocol and `protocol="legacy"` the
        handshake protocol, so a test can prove behavior on both. Without it, the
        client negotiates the newest protocol the server supports.
        """
        if protocol is not None:
            if "mode" in kwargs:
                raise TypeError("Pass either protocol or mode to the MCP client, not both.")
            if protocol not in _PROTOCOL_MODES:
                raise ValueError("MCP client protocol must be 'modern' or 'legacy'.")
            kwargs["mode"] = _PROTOCOL_MODES[protocol]
        if "roots" in kwargs:
            kwargs["roots"] = _normalize_roots(kwargs["roots"])
        return Client(self.server(name), **kwargs)

    def _base_url(self, base_url: str | None) -> str:
        """``base_url``, else the public URL of the application."""

        selected = base_url if base_url is not None else public_base_url(self._owner)
        if selected is None:
            raise ValueError(
                "FastMCP HTTP URLs require base_url, or Stackemic(public_origin=...)."
            )
        return str(selected).rstrip("/")

    def url(
        self, name: str, *, transport: str = "streamable-http", base_url: str | None = None
    ) -> str:
        endpoint = self._transport_endpoint(name, transport)
        if transport not in {"streamable-http", "sse"}:
            raise ValueError(
                "FastMCP client URLs are only available for 'streamable-http' and 'sse'."
            )
        base = self._base_url(base_url)
        if endpoint.url_template is not None:
            return endpoint.url_template.replace("{base_url}", base)
        if endpoint.path is None:
            raise ValueError(f"FastMCP client '{name}' transport '{transport}' has no URL path.")
        return f"{base}{endpoint.path}"

    def command(
        self,
        name: str,
        *,
        app_ref: str,
        transport: str = "stdio",
    ) -> tuple[str, ...]:
        if transport != "stdio":
            raise ValueError("FastMCP client commands are only available for 'stdio'.")
        endpoint = self._transport_endpoint(name, transport)
        if endpoint.command:
            parts = list(part.replace("{app_ref}", str(app_ref)) for part in endpoint.command)
        else:
            parts = [
                "stackemic",
                "stackemic-fastmcp",
                "--app",
                str(app_ref),
                "--server",
                name,
            ]
        return tuple(parts)

    def config(
        self,
        *,
        base_url: str | None = None,
        app_ref: str | None = None,
        transport: str = "streamable-http",
    ) -> dict[str, Any]:
        if transport in {"streamable-http", "sse"}:
            base_url = self._base_url(base_url)
        elif transport == "stdio":
            if app_ref is None:
                raise ValueError("FastMCP client config requires app_ref for stdio.")
        else:
            raise ValueError(
                "FastMCP client config only supports 'streamable-http', 'sse', and 'stdio'."
            )

        entries: dict[str, Any] = {}
        for name in self.names():
            client = self._generated_client(name)
            endpoint = self._transport_endpoint(name, transport)
            key = self._config_key(name)
            entry: dict[str, Any] = {
                "transport": transport,
                "auth": client.auth,
                "installed_auth": client.installed_auth,
                "routes": list(client.routes),
            }
            if transport == "stdio":
                entry["command"] = list(
                    self.command(
                        name,
                        app_ref=str(app_ref),
                        transport=transport,
                    )
                )
            else:
                entry["url"] = self.url(name, transport=transport, base_url=str(base_url))
            if endpoint.path is not None:
                entry["path"] = endpoint.path
            entries[key] = entry
        return {"mcpServers": entries}

    def _generated_client(self, name: str) -> FastMCPGeneratedClient:
        try:
            return self._generated_clients[name]
        except KeyError as exc:
            available = ", ".join(self.names()) or "<none>"
            raise KeyError(
                f"Unknown FastMCP client '{name}'. Available clients: {available}."
            ) from exc

    def _transport_endpoint(self, name: str, transport: str) -> FastMCPTransportEndpoint:
        client = self._generated_client(name)
        try:
            return client.transports[transport]
        except KeyError as exc:
            available = ", ".join(sorted(client.transports)) or "<none>"
            raise ValueError(
                f"FastMCP client '{name}' does not expose transport '{transport}'. "
                f"Available transports: {available}."
            ) from exc

    def _config_key(self, client_name: str) -> str:
        raw = f"{self._app_name}-{client_name}"
        return re.sub(r"[^A-Za-z0-9]+", "-", raw).strip("-").lower()


class FastMCPBundle(ConfiguredRecord):
    managed_components: Mapping[str, tuple[Any, ...]] = cast(
        Mapping[str, tuple[Any, ...]], option(default_factory=dict)
    )
    servers: Mapping[str, Any] = cast(
        Mapping[str, Any],
        option(default_factory=dict),
    )
    mounts: tuple[FastMCPMount, ...] = ()
    runtime_mounts: tuple[FastMCPRuntimeMount, ...] = ()
    generated_clients: Mapping[str, FastMCPGeneratedClient] = cast(
        Mapping[str, FastMCPGeneratedClient],
        option(default_factory=dict),
    )
    clients: FastMCPClientsFacade | None = None
    metadata: Mapping[str, Any] = cast(
        Mapping[str, Any],
        option(default_factory=dict),
    )


def _normalize_roots(roots: Any) -> Any:
    if isinstance(roots, (str, bytes)) or not hasattr(roots, "__iter__"):
        return roots
    normalized: list[Any] = []
    for root in roots:
        if isinstance(root, Path):
            normalized.append(root.expanduser().resolve().as_uri())
        else:
            normalized.append(root)
    return normalized
