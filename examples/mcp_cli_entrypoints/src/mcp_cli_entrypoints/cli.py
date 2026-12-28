"""The Typer application of the project."""

from mcp_cli_entrypoints.app import api
from mcp_cli_entrypoints.endpoints import ENDPOINTS

cli = api.typer.application(endpoints=ENDPOINTS)
