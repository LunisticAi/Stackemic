# Installed application tools

`stackemic tool plan <project>` and `stackemic tool install <project>` enter the project environment from a neutral directory. Core builds one application wheel, checks canonical exports and every script, installs it with uv, and verifies it under the isolated tool interpreter. `stackemic tool upgrade <app>` rebuilds from the recorded project. `list`, `doctor`, and `uninstall` operate only on managed uv tools.

- `bootstrap.py` starts project-environment commands without loading application source in the outer CLI.
- `registry.py` validates and compiles provider `COMMANDS` mappings of ordinary functions. `cli.py` discovers available adapter providers in the project or installed environment.
- `install.py` validates a wheel and its scripts; `probe.py` checks installed exports, payload hashes, scripts, version, and dependencies without starting application lifespan.
- `management.py` owns installation state, wheel snapshots, upgrades, removal, and installed-interpreter dispatch.
- `http.py` provides primary Starlette/FastAPI operations with one registered ASGI output. CLI, FastMCP, and Swagger commands live in their adapter packages.

Installation never edits an MCP client configuration or creates a second application route graph. `stackemic mcp setup <app>` is the separate, explicit step that registers the MCP servers of an app in coding agents.
