# ASGI launcher

Installed ASGI scripts are thin control clients for the core OS-user-wide
application runtime. They do not resolve, proxy, or assemble the installed app.

Application projects declare the canonical file-export resolver under
`stackemic.apps`, then use
the adapter-owned launcher in package scripts:

```toml
[project.entry-points."stackemic.apps"]
shop = "stackemic.runtime.application_service.file_exports:application"

[project.scripts]
shop-serve = "stackemic.adapters.asgi.launcher:main"
```

The launcher resolves only the installed app name, starts or joins
`ApplicationRuntimeClient`, and asks that runtime to bind `--host` and `--port`
on its existing Uvicorn server. HTTP, SSE, and WebSocket requests therefore use
the same event loop, lifespan, application object, and real client peer
identity as the runtime-owned app. The foreground launcher monitors the socket
through a renewable lease, reacquires it after a compatible runtime restart,
and releases it on exit. Concurrent launchers for the same address share the
listener; an abandoned lease expires after a launcher crash. A stale launcher
cannot replace a newer or incompatible installed application generation.

Installed `--reload` is intentionally unsupported: the persistent service owns
the app lifecycle. `run_asgi(app, ...)` remains available only for embedded
callers that already own an assembled ASGI object.
