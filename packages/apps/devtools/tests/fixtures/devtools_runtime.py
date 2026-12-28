from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import uvicorn
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite


def main() -> None:
    project_root = Path(sys.argv[1]).resolve()
    project_key = project_root.name
    project_root.mkdir(parents=True, exist_ok=True)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = int(listener.getsockname()[1])

    class RuntimeProbe(Stack(BaseModel)):
        __tablename__ = "devtools_live_probe"

        @GET("live-check")
        def live_check(self) -> dict[str, str]:
            return {"status": "live", "source": "python-stackemic-runtime"}

        @GET("live-detail")
        def live_detail(self, verbose: bool = False) -> dict[str, bool]:
            return {"verbose": verbose}

    api = Stackemic(
        project_key,
        stacks=[RuntimeProbe],
        database=SQLite(str(project_root / "runtime.sqlite3")),
        mode="dev",
        project_root=project_root,
        runtime_origin=f"http://127.0.0.1:{port}",
        runtime_tools="dev",
        prefix="/api",
        policy_defaults={"auth": {"enabled": False, "required": False}},
        adapters=[
            StarletteAdapter(),
            FastMCPAdapter(),
            TyperAdapter(),
            SwaggerAdapter(),
            WebMCPAdapter(),
        ],
    )

    api.fastmcp.server(
        "operator",
        endpoints={
            "RuntimeProbe.live_check": {
                "tool": {"name": "live_check"},
                "prompt": {"name": "live_check_prompt"},
            }
        },
        transports=("in-process",),
    )
    api.fastmcp.server(
        "auditor",
        endpoints={"RuntimeProbe.live_detail": {"name": "live_detail"}},
        transports=("in-process",),
    )
    api.typer.application("operator", endpoints=["RuntimeProbe.live_check"])
    api.webmcp.surface("browser", endpoints=["RuntimeProbe.live_check"])

    (project_root / "api-config.json").write_text(
        json.dumps(api.config.to_dict(), ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps({"port": port, "project_key": api.runtime_project_ref.key}), flush=True)

    server = uvicorn.Server(
        uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="warning")
    )
    try:
        server.run(sockets=[listener])
    finally:
        listener.close()


if __name__ == "__main__":
    main()
