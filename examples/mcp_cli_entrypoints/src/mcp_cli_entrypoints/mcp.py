"""The FastMCP server of the project."""

from mcp_cli_entrypoints.app import api
from mcp_cli_entrypoints.endpoints import ENDPOINTS

mcp = api.fastmcp.server(
    endpoints=ENDPOINTS,
    mount="/agents",
    transports=("in-process", "streamable-http", "stdio"),
    port=8123,
    show_banner=False,
)
