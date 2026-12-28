"""A task spawned during a request owns its own transaction.

``asyncio.create_task`` copies every context variable of the request, including
the active execution scope. In-process calls from that task must not join the
request scope: they open their own root transaction and commit it.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.core.contracts.commit import CommitPolicy
from stackemic.core.errors import ExecutionScopeClosedError
from stackemic.core.session import nested_endpoint_call
from stackemic.databases.sqlite import SQLite
from stackemic.runtime.serve.context_services.transactions import TransactionCallbacks
from stackemic.runtime.serve.execution.lifecycle import ExecutionSessionLease
from stackemic.runtime.serve.execution.scope import ExecutionScope
from starlette.testclient import TestClient

_WAIT_SECONDS = 10


class TaskBoundaryWriter(Stack(BaseModel)):
    __tablename__ = "task_boundary_writers"

    name: str

    @POST("write")
    def write(self, name: str) -> str:
        Session.add(TaskBoundaryWriter(name=name))
        Session.commit()
        return name

    @POST("awrite")
    async def awrite(self, name: str) -> str:
        Session.add(TaskBoundaryWriter(name=name))
        await Session.acommit()
        return name

    @GET("explicit-write")
    def explicit_write(self, name: str) -> str:
        """A GET route commits only through an authored root ``Session.commit()``."""
        Session.add(TaskBoundaryWriter(name=name))
        Session.commit()
        return name

    @GET("explicit-awrite")
    async def explicit_awrite(self, name: str) -> str:
        Session.add(TaskBoundaryWriter(name=name))
        await Session.acommit()
        return name


class _Harness:
    def __init__(self) -> None:
        self.app: Stackemic | None = None
        self.request_done = threading.Event()
        self.task_done = threading.Event()
        self.errors: list[BaseException] = []

    async def background_write(self, name: str, *, method: str) -> None:
        try:
            await anyio.to_thread.run_sync(self.request_done.wait, _WAIT_SECONDS)
            assert self.app is not None
            await getattr(self.app.astack(TaskBoundaryWriter), method)(name=name)
        except BaseException as exc:  # noqa: BLE001 - the test reports the failure
            self.errors.append(exc)
        finally:
            self.task_done.set()

    async def concurrent_write(self, name: str, *, method: str) -> None:
        try:
            assert self.app is not None
            await getattr(self.app.astack(TaskBoundaryWriter), method)(name=name)
        except BaseException as exc:  # noqa: BLE001 - the test reports the failure
            self.errors.append(exc)
        finally:
            self.task_done.set()


harness = _Harness()


class TaskBoundaryLauncher(Stack(BaseModel)):
    __tablename__ = "task_boundary_launchers"

    name: str

    @POST("launch-after")
    async def launch_after(self, name: str, method: str, nested: bool = False) -> str:
        if nested:
            with nested_endpoint_call():
                asyncio.get_running_loop().create_task(
                    harness.background_write(name, method=method)
                )
        else:
            asyncio.get_running_loop().create_task(harness.background_write(name, method=method))
        return "started"

    @POST("launch-during")
    async def launch_during(self, name: str, method: str) -> str:
        Session.add(TaskBoundaryWriter(name=f"request-{name}"))
        task = asyncio.get_running_loop().create_task(harness.concurrent_write(name, method=method))
        await task
        raise RuntimeError("request fails after its task wrote")


def _runtime(path: Path) -> Stackemic:
    app = Stackemic(
        "task-boundary",
        stacks=[TaskBoundaryWriter, TaskBoundaryLauncher],
        database=SQLite(str(path)),
        project_root=path.parent,
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
    )
    return app


def _path(app: Stackemic, method_name: str) -> str:
    return next(route.path for route in app.config.routes if route.method_name == method_name)


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "task-boundary.sqlite"


@pytest.fixture
def runtime(database_path: Path) -> Stackemic:
    global harness
    harness = _Harness()
    app = _runtime(database_path)
    harness.app = app
    return app


def _committed_names(path: Path) -> list[str]:
    """Read through a separate connection, so only committed rows are visible."""
    with closing(sqlite3.connect(path)) as connection, connection:
        rows = connection.execute("SELECT name FROM task_boundary_writers ORDER BY name")
        return [row[0] for row in rows]


@pytest.mark.parametrize("method", ["write", "awrite", "explicit_write", "explicit_awrite"])
@pytest.mark.parametrize("nested", [False, True])
def test_task_write_after_the_request_ends_is_committed(
    runtime: Stackemic, database_path: Path, method: str, nested: bool
) -> None:
    with TestClient(runtime.app) as client:
        response = client.post(
            _path(runtime, "launch_after"),
            json={"name": "after", "method": method, "nested": nested},
        )
        assert response.status_code == 201
        harness.request_done.set()
        assert harness.task_done.wait(_WAIT_SECONDS)
        assert harness.errors == []
        assert _committed_names(database_path) == ["after"]


@pytest.mark.parametrize("method", ["write", "awrite", "explicit_write", "explicit_awrite"])
def test_task_write_during_the_request_has_its_own_transaction(
    runtime: Stackemic, database_path: Path, method: str
) -> None:
    with TestClient(runtime.app, raise_server_exceptions=False) as client:
        response = client.post(
            _path(runtime, "launch_during"), json={"name": "during", "method": method}
        )
        assert response.status_code >= 500
        assert harness.task_done.wait(_WAIT_SECONDS)
        assert harness.errors == []
        assert _committed_names(database_path) == ["during"]


class _Db:
    def __init__(self) -> None:
        self.commits = 0
        self.flushes = 0

    def commit(self) -> None:
        self.commits += 1

    def flush(self) -> None:
        self.flushes += 1


def _closed_scope(db: _Db) -> ExecutionScope:
    scope = ExecutionScope(
        app=object(),
        config=None,
        bindings=None,
        operation_spec=SimpleNamespace(
            commit_policy=CommitPolicy.COMMIT_ON_SUCCESS, owner="Owner", method_name="run"
        ),
        execution_request=None,
        transaction=TransactionCallbacks(),
    )
    scope.lease = ExecutionSessionLease(db=db)
    scope.owns_transaction = True
    scope.closed = True
    return scope


@pytest.mark.parametrize("nested", [False, True])
def test_commit_through_a_closed_scope_raises(nested: bool) -> None:
    db = _Db()
    scope = _closed_scope(db)

    with pytest.raises(ExecutionScopeClosedError):
        scope.commit_explicitly(nested=nested)

    assert (db.commits, db.flushes) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True])
async def test_async_commit_through_a_closed_scope_raises(nested: bool) -> None:
    db = _Db()
    scope = _closed_scope(db)

    with pytest.raises(ExecutionScopeClosedError):
        await scope.commit_explicitly_async(nested=nested)

    assert (db.commits, db.flushes) == (0, 0)
