import asyncio
import os
from pathlib import Path

from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing import write_initial_revision


class Echo(Stack(BaseModel)):
    __tablename__ = "webmcp_echoes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST("echo/{item_id}")
    def echo(self, item_id: str, message) -> dict[str, str]:
        row = Echo(message=message)
        Session.add(row)
        Session.commit()
        return {"item_id": item_id, "message": row.message}

    @POST
    def hidden(self, message) -> dict[str, str]:
        return {"message": message, "path": "/api/echo/hidden"}

    @GET("wait/{item_id}")
    async def wait(self, item_id: str) -> dict[str, str]:
        await asyncio.sleep(2)
        return {"item_id": item_id}


project_key = os.environ.get("STACKEMIC_WEBMCP_PROJECT_KEY", "typescript-webmcp-e2e")
database_path = Path(
    os.environ.get("STACKEMIC_WEBMCP_DATABASE", "/tmp/stackemic-webmcp-e2e.sqlite3")
)
api = Stackemic(
    project_key,
    stacks=[Echo],
    database=SQLite(database_path),
    project_root=database_path.parent,
    mode="dev",
    schema_management={"mode": "bootstrap"},
    prefix="/api",
    adapters=[StarletteAdapter(), WebMCPAdapter()],
    runtime_tools="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
if not migration_target(api).has_application_revisions:
    write_initial_revision(api)
api.webmcp.surface("public", endpoints=["Echo.echo", "Echo.wait"])
app = api.app
