"""Server runtime command helpers for Stackemic CLI."""

from __future__ import annotations

import os
from typing import Any

from .run_loader import inject_runtime_origin, load_server_target


def _run_server(args: Any) -> int:
    """Run the Stackemic application with uvicorn."""
    try:
        import uvicorn
    except ImportError:
        print("Error: uvicorn is required to run the server.")
        print("Install an ASGI server such as uvicorn and a Stackemic ASGI adapter package.")
        return 1

    app_path = args.app
    host = args.host
    port = args.port
    reload = args.reload
    processes = args.processes
    log_level = args.log_level

    print("Starting Stackemic server...")
    print(f"  App: {app_path}")
    print(f"  Host: {host}")
    print(f"  Port: {port}")
    print(f"  Reload: {reload}")
    if processes > 1:
        print(f"  Processes: {processes}")
    print("")

    try:
        app_obj, target, factory = load_server_target(
            app_path, import_string=reload or processes > 1
        )
    except Exception as exc:
        print(f"Error: {exc}")
        return 1

    live_discovery_enabled = inject_runtime_origin(app_obj, host=host, port=port)
    if not live_discovery_enabled:
        print("Live DevTools discovery is disabled for non-loopback host.")

    workers = processes if not reload else 1
    # Uvicorn workers build the application themselves, so only they can name what
    # does not work with several processes.
    previous = os.environ.get("STACKEMIC_SERVER_PROCESSES")
    os.environ["STACKEMIC_SERVER_PROCESSES"] = str(workers)
    try:
        uvicorn.run(
            target,
            factory=factory,
            host=host,
            port=port,
            reload=reload,
            workers=workers,
            log_level=log_level,
        )
        return 0
    except Exception as e:
        print(f"Error starting server: {e}")
        return 1
    finally:
        if previous is None:
            os.environ.pop("STACKEMIC_SERVER_PROCESSES", None)
        else:
            os.environ["STACKEMIC_SERVER_PROCESSES"] = previous


__all__ = ["_run_server"]
