# Developer MCP Module

This package owns Stackemic's local developer MCP application.

- `app.py` owns the only `Stackemic(...)` composition root.
- `domains/` owns project analysis, trusted-project catalog, and application-runtime MCP surfaces.
- `integrations/` owns fixed-root analysis, project discovery, and guarded runtime control.
- `runtime.py` injects those services through application context.

CLI parsing and stdio launch dispatch live in `stackemic_mcp.server`. FastMCP transport projection
remains owned by the external `stackemic-fastmcp` adapter package.
