"""The FastMCP server of the tracker."""

from tracker.app import api

mcp = api.fastmcp.server(transports=("in-process", "streamable-http", "stdio"))
