"""Application loaders that CLI worker process tests import in spawned children."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.sdk import ApplicationInvocationContext
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.errors.types import NotFoundError
from stackemic.databases import SQLite

_invocations = 0


class _WorkerCLI:
    def main(
        self,
        argv: list[str],
        *,
        workspace: Path,
        invocation_context: ApplicationInvocationContext,
        application: str | None = None,
    ) -> int:
        global _invocations
        _invocations += 1
        command, *arguments = argv
        if command == "identity":
            print(f"pid={os.getpid()} invocations={_invocations} workspace={workspace}")
            print(f"application={application} request_id={invocation_context.request_id}")
            return 0
        if command == "spin":
            started = time.time()
            deadline = time.process_time() + float(arguments[0])
            while time.process_time() < deadline:
                pass
            print(f"pid={os.getpid()} started={started} finished={time.time()}")
            return 0
        if command == "work":
            total = 0
            for value in range(int(arguments[0])):
                total = (total + value * value) % 1_000_003
            print(total)
            return 0
        if command == "block":
            Path(arguments[0]).write_text(str(os.getpid()), encoding="utf-8")
            while True:
                time.sleep(0.05)
        if command == "crash":
            os._exit(9)
        if command == "fail":
            raise RuntimeError(f"failed with {invocation_context.headers['authorization']}")
        if command == "exit":
            raise SystemExit(int(arguments[0]))
        if command == "env":
            print(os.environ.get(arguments[0], "<unset>"))
            return 0
        return 2


def worker_application() -> Any:
    return SimpleNamespace(name="worker-app", cli=_WorkerCLI())


def application_without_cli() -> Any:
    return SimpleNamespace(name="worker-app", cli=None)


def failing_application() -> Any:
    raise RuntimeError("application assembly failed")


def stackemic_application() -> Any:
    """Assemble a real application with a file database and a generated CLI."""

    from stackemic import GET, Model, SchemaManagementConfig, Stack, Stackemic
    from stackemic.adapters.cli import TyperAdapter
    from stackemic.databases import SQLite

    from packages.stackemic.tests.integration._entrypoints import bind_cli

    class WorkerRecord(Stack(Model)):
        __tablename__ = "cli_worker_records"

        @GET("")
        def list(self) -> list[dict[str, int]]:
            return [{"pid": os.getpid()}]

    application = Stackemic(
        "cli-worker-records",
        stacks=[WorkerRecord],
        database=SQLite(os.environ["STACKEMIC_TEST_CLI_WORKER_DATABASE"]),
        adapters=[TyperAdapter()],
        plugins=[],
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=Path(os.environ["STACKEMIC_TEST_CLI_WORKER_DATABASE"]).parent,
    )
    bind_cli(application, include=("WorkerRecord.*",), access=False)
    return application


def stackemic_application_with_lifecycle() -> Any:
    """Assemble the record application with start and stop hooks."""

    application = stackemic_application()
    record = Path(os.environ["STACKEMIC_TEST_CLI_WORKER_LIFECYCLE"])

    def _write(line: str) -> None:
        with record.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    @application.on_start
    def _started(event: Any) -> None:
        _write(f"start:{event.reason}")

    @application.on_stop
    def _stopped(event: Any) -> None:
        _write(f"stop:{event.reason}")

    return application


# Factory source bindings such as data and entry are injected by the Factory metaclass.
class FileCatalog(Factory, refreshable=True):
    def load(self):
        names = json.loads(Path(os.environ["STACKEMIC_TEST_FACTORY_CATALOG"]).read_text("utf-8"))
        return SimpleNamespace(
            entries=[SimpleNamespace(name=name.capitalize(), slug=name) for name in names]
        )

    for entry in data.entries:  # noqa: F821

        class Item(Stack(BaseModel)):
            __name__ = f"{entry.name}Item"  # noqa: F821

            @GET(f"items/{entry.slug}", auth=False)  # noqa: F821
            def read(self) -> dict:
                return {"item": entry.slug}  # noqa: F821


def refreshable_application() -> Any:
    """Assemble an application whose refreshable Factory reads a catalog file."""

    application = Stackemic(
        "worker-app",
        factories=[FileCatalog],
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    application.typer.application("ops", endpoints="*")
    return application


class Desk(Stack(BaseModel)):
    """Endpoints that report the process they run in."""

    @GET("where", auth=False)
    def where(self, name: str, path: Path = Path("notes.txt")) -> dict:
        from stackemic.adapters.cli.workspace import current_cli_workspace

        return {
            "pid": os.getpid(),
            "name": name,
            "path": path.name,
            "workspace": str(current_cli_workspace()),
            "caller": os.environ.get("STACKEMIC_TEST_CALLER", "<unset>"),
        }

    @GET("local", auth=False)
    def local(self) -> dict:
        return {"pid": os.getpid()}

    @GET("refuse", auth=False)
    def refuse(self) -> dict:
        raise NotFoundError("No such desk")

    @GET("leave", auth=False)
    async def leave(self) -> dict:
        raise SystemExit(3)

    @GET("wait", auth=False)
    async def wait(self, marker: Path) -> dict:
        marker.write_text("running", encoding="utf-8")
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.2)
            marker.write_text("ended", encoding="utf-8")
        return {}


def service_command_application() -> Any:
    """Assemble an application whose commands run in the runtime service."""

    application = Stackemic(
        "worker-app",
        stacks=[Desk],
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    application.typer.application(
        "ops",
        endpoints={
            "Desk.where": {"run_in": "service"},
            "Desk.local": {},
            "Desk.refuse": {"run_in": "service"},
            "Desk.leave": {"run_in": "service"},
            "Desk.wait": {"run_in": "service"},
        },
    )
    return application
