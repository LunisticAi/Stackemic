# One selection for a CLI and an MCP server

`endpoints.py` selects two endpoints, gives them public names, and renames one argument. `cli.py`
and `mcp.py` pass the same object to their builders:

```python
ENDPOINTS = [
    {
        "User.identity": {
            "name": "users.identity",
            "arguments": {"name": {"name": "person"}},
        },
    },
    # ...
]
```

| Endpoint | CLI command | MCP tool | Argument |
| --- | --- | --- | --- |
| `User.register` | `users register` | `users_register` | `person` |
| `User.identity` | `users identity` | `users_identity` | `person` |

The selection changes names only. The help text and the tool descriptions come from the endpoint
docstrings and from `doc=` on `User.name`. Options of one transport, such as the port and
the mount path, stay in `mcp.py`.

## Run

```bash
cd examples/mcp_cli_entrypoints
uv sync
uv run mcp-cli-entrypoints users register --person Ada
uv run mcp-cli-entrypoints users identity --person Ada
uv run fastmcp call --command "uv run mcp-cli-entrypoints-mcp" users_identity person=Ada
```

The last two commands return the same user: one through the CLI, one through the MCP server.
