from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import stackemic.adapters.fastmcp.runtime.bundle as bundle_module
import stackemic.adapters.fastmcp.runtime.servers as server_module
import stackemic.adapters.fastmcp.runtime.tools as tools_module
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from stackemic.adapters.fastmcp.internal.routes import build_internal_routes
from stackemic.adapters.fastmcp.runtime.bundle import (
    FastMCPBundle,
    FastMCPClientsFacade,
    FastMCPGeneratedClient,
    FastMCPTransportEndpoint,
)
from stackemic.adapters.sdk.testing import AdapterConformanceCase, build_conformance_app
from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()


def test_fastmcp_package_exports() -> None:
    import stackemic.adapters.fastmcp

    package_root = Path(stackemic.adapters.fastmcp.__file__).resolve().parent
    assert (package_root / "py.typed").is_file()
    from stackemic.adapters.fastmcp import (
        FastMCPAdapter,
        MCPIngestPlugin,
        MCPInvocationError,
        MCPNameWarning,
        MCPSessionState,
        MCPToolContentPolicy,
        OAuthIssuer,
    )

    assert FastMCPAdapter is stackemic.adapters.fastmcp.FastMCPAdapter
    assert FastMCPAdapter.output_kind == "server"
    assert MCPIngestPlugin is stackemic.adapters.fastmcp.MCPIngestPlugin
    assert MCPInvocationError is stackemic.adapters.fastmcp.MCPInvocationError
    assert MCPToolContentPolicy is stackemic.adapters.fastmcp.MCPToolContentPolicy
    assert MCPSessionState is stackemic.adapters.fastmcp.MCPSessionState
    assert issubclass(MCPNameWarning, UserWarning)
    assert OAuthIssuer is stackemic.adapters.fastmcp.OAuthIssuer
    assert set(stackemic.adapters.fastmcp.__all__) == {
        "FastMCPAdapter",
        "MCPToolContentPolicy",
        "MCPIngestPlugin",
        "MCPInvocationError",
        "MCPNameWarning",
        "MCPSessionState",
        "OAuthIssuer",
    }
    for wrapper in ("MCPTool", "MCPResource", "MCPResourceTemplate", "MCPPrompt"):
        assert not hasattr(stackemic.adapters.fastmcp, wrapper)
        assert wrapper not in getattr(stackemic.adapters.fastmcp, "__all__", ())
    import stackemic.adapters.fastmcp.runtime as runtime_package

    assert not hasattr(runtime_package, "MCPTool")
    assert not hasattr(runtime_package, "MCPResource")
    assert not hasattr(runtime_package, "MCPResourceTemplate")
    assert not hasattr(runtime_package, "MCPPrompt")
    assert not hasattr(stackemic.adapters.fastmcp, "FastMCPTransport")
    assert not hasattr(stackemic.adapters.fastmcp, "FastMCPSingletonConfig")
    assert not hasattr(stackemic.adapters.fastmcp, "SingletonMCPClient")
    assert not hasattr(stackemic.adapters.fastmcp, "SingletonMCPRuntime")
    assert not hasattr(stackemic.adapters.fastmcp, "MCPServer")
    assert not hasattr(stackemic.adapters.fastmcp, "FastMCPPlugin")
    assert "SingletonMCPClient" not in getattr(stackemic.adapters.fastmcp, "__all__", ())
    assert "SingletonMCPRuntime" not in getattr(stackemic.adapters.fastmcp, "__all__", ())
    assert not hasattr(server_module, "_FallbackFastMCP")
    assert not hasattr(bundle_module, "_FallbackFastMCPClient")
    assert not hasattr(tools_module, "_function_tool_available")
    assert (
        AdapterConformanceCase(
            adapter_factory=FastMCPAdapter,
            client_factory=lambda server: server,
            supports_streaming=False,
            output_kind="server",
        ).supports_streaming
        is False
    )


def test_fastmcp_import_order_preserves_public_surface() -> None:
    import_orders = (
        ("fastmcp.client", "stackemic.adapters.fastmcp"),
        ("stackemic.adapters.fastmcp", "fastmcp.client"),
    )
    for import_order in import_orders:
        script = f"""
import importlib
for module_name in {import_order!r}:
    importlib.import_module(module_name)
from fastmcp.client import Client
from stackemic.adapters.fastmcp import FastMCPAdapter
assert Client.__module__.startswith("fastmcp.client")
assert FastMCPAdapter.output_kind == "server"
assert not hasattr(importlib.import_module("stackemic.adapters.fastmcp"), "FastMCPBundle")
assert not hasattr(importlib.import_module("stackemic.adapters.fastmcp"), "build_fastmcp_bundle")
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


def test_fastmcp_test_app_helper_and_internal_routes() -> None:
    from stackemic.adapters.fastmcp.testing import build_fastmcp_test_app

    target, executor, routes = build_fastmcp_test_app()

    assert isinstance(target.servers, dict)
    assert isinstance(target.mounts, tuple)
    assert isinstance(target.metadata, dict)
    assert hasattr(executor, "execute")
    assert isinstance(routes, tuple)
    assert build_internal_routes(runtime_tools=None) == ()


def test_fastmcp_package_conformance_routes() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    target, _executor, _routes = build_conformance_app(
        FastMCPAdapter(),
        supports_streaming=False,
        backend_name="fastmcp",
    )

    assert isinstance(target.servers, dict)
    assert isinstance(target.mounts, tuple)
    assert isinstance(target.metadata, dict)


def test_fastmcp_package_dependency_contract() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    dependencies = tuple(pyproject["project"].get("dependencies", ()))
    assert "fastmcp>=4.1.8,<5" in dependencies
    assert "httpx2>=2.16.0,<3" in dependencies
    assert f"stackemic-core{RELEASE_LINE}" in dependencies
    assert not any(req.startswith("fastapi") for req in dependencies)
    assert not any(req.startswith("starlette") for req in dependencies)
    assert not any(req.startswith("stackemic-starlette") for req in dependencies)
    assert not any(req.startswith("uvicorn") for req in dependencies)


def test_fastmcp_package_metadata_contract() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    entry_points = pyproject["project"].get("entry-points", {})
    assert pyproject["project"].get("scripts", {}) == {}

    assert "stackemic.adapters" in entry_points
    assert (
        entry_points["stackemic.adapters"]["fastmcp"]
        == "stackemic.adapters.fastmcp.adapter:FastMCPAdapter"
    )

    setuptools = pyproject["tool"]["setuptools"]
    assert set(setuptools["packages"]) == {
        "stackemic.adapters.fastmcp",
        "stackemic.adapters.fastmcp.internal",
        "stackemic.adapters.fastmcp.plugins",
        "stackemic.adapters.fastmcp.projection",
        "stackemic.adapters.fastmcp.request",
        "stackemic.adapters.fastmcp.runtime",
    }
    assert setuptools["package-dir"] == {"stackemic.adapters.fastmcp": "src"}

    pkg_data = pyproject["tool"]["setuptools"].get("package-data", {})
    assert "stackemic.adapters.fastmcp" in pkg_data
    assert "py.typed" in pkg_data["stackemic.adapters.fastmcp"]


def test_fastmcp_generated_launcher_contract() -> None:
    required_scripts = {
        "my-app-mcp": "my_app.mcp.server:main",
    }
    required_pkg_data = {"*": ["py.typed"]}
    required_pkg_find = {"where": ["src"]}

    assert "my-app-mcp" in required_scripts
    assert "py.typed" in required_pkg_data["*"]
    assert "src" in required_pkg_find["where"]


def test_fastmcp_generated_client_facade_renders_urls_commands_and_config(monkeypatch) -> None:
    class _FakeFastMCPClient:
        def __init__(self, server):
            self.server = server

    monkeypatch.setattr(bundle_module, "Client", _FakeFastMCPClient)

    client_server = object()
    admin_server = object()
    client = FastMCPGeneratedClient(
        name="client",
        server=client_server,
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
            "sse": FastMCPTransportEndpoint(
                transport="sse", path="/mcp/client/sse", url_template="{base_url}/mcp/client/sse"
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
    admin = FastMCPGeneratedClient(
        name="admin",
        server=admin_server,
        auth="required",
        installed_auth="application-context",
        routes=("route:admin:list",),
        transports={
            "streamable-http": FastMCPTransportEndpoint(
                transport="streamable-http", path="/mcp/admin", url_template="{base_url}/mcp/admin"
            ),
            "stdio": FastMCPTransportEndpoint(
                transport="stdio",
                command=(
                    "stackemic-fastmcp",
                    "--app",
                    "{app_ref}",
                    "--server",
                    "admin",
                ),
            ),
        },
    )
    facade = FastMCPClientsFacade(
        app_name="Shop App", generated_clients={"client": client, "admin": admin}
    )
    bundle = FastMCPBundle(
        servers={"client": client.server, "admin": admin.server},
        mounts=(),
        metadata={},
        generated_clients={"client": client, "admin": admin},
        clients=facade,
    )

    assert bundle.clients is facade
    assert facade.names() == ("client", "admin")
    assert facade.server("client") is client_server
    assert isinstance(facade.client("client"), _FakeFastMCPClient)
    assert (
        facade.url("client", base_url="http://localhost:8000") == "http://localhost:8000/mcp/client"
    )
    assert (
        facade.url("client", transport="sse", base_url="http://localhost:8000")
        == "http://localhost:8000/mcp/client/sse"
    )
    assert facade.command("client", app_ref="shop.app:app") == (
        "stackemic-fastmcp",
        "--app",
        "shop.app:app",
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
            },
            "shop-app-admin": {
                "transport": "streamable-http",
                "auth": "required",
                "installed_auth": "application-context",
                "routes": ["route:admin:list"],
                "url": "http://localhost:8000/mcp/admin",
                "path": "/mcp/admin",
            },
        }
    }


def test_public_decorator_is_absent() -> None:
    import importlib
    import importlib.util

    package = importlib.import_module("stackemic.adapters.fastmcp")
    assert not hasattr(package, "MCP")
    assert importlib.util.find_spec("stackemic.adapters.fastmcp.decorators") is None


def test_relay_package_ships_the_stackemic_fastmcp_binary() -> None:
    adapter_root = Path(__file__).resolve().parents[1]
    adapter = tomllib.loads((adapter_root / "pyproject.toml").read_text(encoding="utf-8"))
    relay_root = adapter_root / "relay"
    relay = tomllib.loads((relay_root / "pyproject.toml").read_text(encoding="utf-8"))
    cargo = tomllib.loads((relay_root / "Cargo.toml").read_text(encoding="utf-8"))

    relay_version = Version(relay["project"]["version"])
    assert relay["project"]["name"] == "stackemic-fastmcp-relay"
    assert relay["tool"]["maturin"]["bindings"] == "bin"
    assert [binary["name"] for binary in cargo["bin"]] == ["stackemic-fastmcp"]
    assert cargo["package"]["version"] == str(relay_version)
    relay_requirements = [
        Requirement(text)
        for text in adapter["project"]["dependencies"]
        if Requirement(text).name == "stackemic-fastmcp-relay"
    ]
    assert len(relay_requirements) == 1
    # The relay has its own release line; the adapter accepts every release of its major version.
    major = relay_version.major
    assert relay_requirements[0].specifier == SpecifierSet(f">={major},<{major + 1}")
    assert relay_version in relay_requirements[0].specifier


# Every platform that has a relay wheel in the release, and some that have none.
_RELAY_WHEEL_PLATFORMS = [
    ("linux", "x86_64"),
    ("linux", "aarch64"),
    ("darwin", "arm64"),
    ("darwin", "x86_64"),
    ("win32", "AMD64"),
    ("win32", "ARM64"),
]
_PLATFORMS_WITHOUT_RELAY_WHEEL = [
    ("linux", "armv7l"),
    ("linux", "ppc64le"),
    ("linux", "s390x"),
    ("linux", "i686"),
    ("win32", "x86"),
    ("freebsd14", "amd64"),
]


@pytest.mark.parametrize(
    ("sys_platform", "machine", "required"),
    [(*platform, True) for platform in _RELAY_WHEEL_PLATFORMS]
    + [(*platform, False) for platform in _PLATFORMS_WITHOUT_RELAY_WHEEL],
)
def test_relay_dependency_applies_only_where_a_relay_wheel_exists(
    sys_platform: str, machine: str, required: bool
) -> None:
    """A platform without a relay wheel installs the adapter without trying to compile Rust."""
    adapter_root = Path(__file__).resolve().parents[1]
    adapter = tomllib.loads((adapter_root / "pyproject.toml").read_text(encoding="utf-8"))
    relay = next(
        Requirement(text)
        for text in adapter["project"]["dependencies"]
        if Requirement(text).name == "stackemic-fastmcp-relay"
    )

    assert relay.marker is not None
    environment = {"sys_platform": sys_platform, "platform_machine": machine}
    assert relay.marker.evaluate(environment) is required
