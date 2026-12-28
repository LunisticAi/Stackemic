from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event, Lock, get_ident
from typing import Any, AsyncIterator

import anyio
import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic, watch
from stackemic.core.context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    get_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import StackemicError
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.serve.execution import payload as payload_module
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.vectors.proxy import Vectors

_callback_runs: list[str] = []
_transaction_events: list[str] = []
_stream_observations: list[dict[str, Any]] = []
_watcher_observations: list[dict[str, Any]] = []


class ManagedPrivateProbe(BaseModel):
    __tablename__ = "managed_private_probes"

    record_name: str | None = None

    def succeed(self, value: str) -> dict[str, Any]:
        return {
            "value": value,
            "session": Session.require_bound(),
            "vectors": Vectors.get(),
            "endpoint_context": get_current_endpoint_context(),
            "transaction": self.transaction,
        }

    def fail(self, message: str) -> None:
        raise ValueError(message)

    def defer(self, label: str) -> str:
        self.transaction.before_commit(_callback_runs.append, label)
        return label

    def callbacks_fail_fast(self) -> str:
        session = Session.require_bound()

        def first() -> None:
            _callback_runs.append(f"first:{id(Session.require_bound()) == id(session)}")

        def fail() -> None:
            _callback_runs.append("failed")
            raise RuntimeError("callback failed")

        self.transaction.before_commit(first)
        self.transaction.before_commit(fail)
        self.transaction.before_commit(_callback_runs.append, "must-not-run")
        return "queued"

    def manual_commit_commits_at_once(self) -> str:
        Session.commit()
        self.transaction.before_commit(_callback_runs.append, "after-authored-commit")
        return "deferred"

    def nested_commit(self, label: str) -> str:
        Session.add(ManagedPrivateProbe(record_name=label))
        Session.commit()
        return label

    def commit_in_steps(self, first: str, second: str) -> str:
        Session.add(ManagedPrivateProbe(record_name=first))
        Session.commit()
        _transaction_events.append("after-first-commit")
        Session.add(ManagedPrivateProbe(record_name=second))
        return second

    def commit_then_fail(self, first: str, second: str) -> None:
        Session.add(ManagedPrivateProbe(record_name=first))
        Session.commit()
        Session.add(ManagedPrivateProbe(record_name=second))
        raise RuntimeError("after commit")

    def commit_with_callbacks(self) -> str:
        self.transaction.before_commit(_callback_runs.append, "before-first-commit")
        Session.commit()
        self.transaction.before_commit(_callback_runs.append, "before-second-commit")
        return "done"

    async def commit_in_steps_async(self, first: str, second: str) -> str:
        async def async_callback() -> None:
            _callback_runs.append("async-callback")

        Session.add(ManagedPrivateProbe(record_name=first))
        self.transaction.before_commit(async_callback)
        await Session.commit()
        _transaction_events.append("after-first-commit")
        Session.add(ManagedPrivateProbe(record_name=second))
        return second

    def commit_then_park(self, label: str, started: Event, release: Event) -> str:
        Session.add(ManagedPrivateProbe(record_name=label))
        Session.commit()
        started.set()
        release.wait(timeout=10)
        return label

    def calls_nested_commit_then_fails(self, label: str) -> None:
        ManagedPrivateProbe.nested_commit(label=label)
        raise RuntimeError("root failed")

    def callback_thread(self) -> dict[str, Any]:
        callback_threads: list[int] = []
        self.transaction.before_commit(lambda: callback_threads.append(get_ident()))
        return {"handler": get_ident(), "callbacks": callback_threads}

    def nested_leaf(self, label: str) -> dict[str, Any]:
        return {"label": label, "session": Session.require_bound()}

    def nested_root(self, label: str) -> dict[str, Any]:
        root_session = Session.require_bound()
        leaf = ManagedPrivateProbe.nested_leaf(label=label)
        return {
            "root_session": root_session,
            "leaf_session": leaf["session"],
        }

    async def concurrent(self, label: str) -> dict[str, Any]:
        session_before = Session.require_bound()
        endpoint_before = get_current_endpoint_context()
        await anyio.sleep(0.02)
        return {
            "label": label,
            "session": session_before,
            "session_after": Session.require_bound(),
            "endpoint": endpoint_before,
            "endpoint_after": get_current_endpoint_context(),
            "vectors": Vectors.get(),
        }

    async def wait_for_release(self, started: Event, release: Event) -> str:
        started.set()
        await anyio.to_thread.run_sync(release.wait)
        return "released"

    @watch("managed-watcher.json")
    def watched_reload(self) -> None:
        _watcher_observations.append(
            {
                "session": Session.require_bound(),
                "vectors": Vectors.get(),
                "endpoint": get_current_endpoint_context(),
                "transaction": self.transaction,
                "self": self,
                "event": self.ctx.watcher_event.snapshot.current,
            }
        )

    @watch("managed-watcher-commit.json")
    def watched_commit_in_steps(self) -> None:
        Session.add(ManagedPrivateProbe(record_name="watch-first"))
        Session.commit()
        Session.add(ManagedPrivateProbe(record_name="watch-second"))

    async def stream_values(
        self,
        *,
        fail_after_first: bool = False,
    ) -> AsyncIterator[int]:
        self.transaction.before_commit(_callback_runs.append, "stream-finished")
        for value in range(2):
            _stream_observations.append(
                {
                    "session": Session.require_bound(),
                    "vectors": Vectors.get(),
                    "endpoint": get_current_endpoint_context(),
                    "transaction": self.transaction,
                    "self": self,
                }
            )
            yield value
            if value == 0 and fail_after_first:
                raise RuntimeError("stream failed")
            await anyio.sleep(0)

    async def stream_commit_in_steps(self) -> AsyncIterator[int]:
        Session.add(ManagedPrivateProbe(record_name="stream-first"))
        await Session.acommit()
        yield 0
        Session.add(ManagedPrivateProbe(record_name="stream-second"))


class ManualCommitRoutes(Stack(BaseModel)):
    __route__ = "manual-commit"

    @POST
    def explicit_commit(self, label: str, callback_label: str) -> str:
        Session.add(ManagedPrivateProbe(record_name=label))

        def add_callback_row() -> None:
            _transaction_events.append("callback")
            Session.add(ManagedPrivateProbe(record_name=callback_label))

        self.transaction.before_commit(add_callback_row)
        Session.commit()
        return label

    @POST
    def no_explicit_commit(self, label: str) -> str:
        Session.add(ManagedPrivateProbe(record_name=label))
        return label

    @POST
    def root_calls_nested_then_fails(self, label: str) -> None:
        ManagedPrivateProbe.nested_commit(label=label)
        raise RuntimeError("root failed")

    @POST
    def checkpoint_then_fail(self, checkpoint: str, pending: str) -> None:
        Session.add(ManagedPrivateProbe(record_name=checkpoint))
        Session.commit()
        Session.add(ManagedPrivateProbe(record_name=pending))
        raise RuntimeError("after checkpoint")

    @POST
    def commit_then_continue(self, first: str, second: str) -> list[str]:
        Session.add(ManagedPrivateProbe(record_name=first))
        Session.commit()
        Session.add(ManagedPrivateProbe(record_name=second))
        return [
            row.record_name
            for row in Session.query(ManagedPrivateProbe)
            .order_by(ManagedPrivateProbe.record_name)
            .all()
        ]

    @GET
    def persisted_labels(self) -> list[str]:
        return [
            row.record_name
            for row in Session.query(ManagedPrivateProbe)
            .order_by(ManagedPrivateProbe.record_name)
            .all()
            if row.record_name is not None
        ]


class ManagedPrivateSurface(Stack(BaseModel)):
    __tablename__ = "managed_private_surfaces"

    def ping(self, value: str) -> str:
        return value


def _watcher_key(app, method_name: str, name: str = "default") -> str:
    from stackemic.core.models.watch_targets import watcher_registry_key

    spec = next(
        item
        for item in app._managed_execution.private_registry.all()
        if item.method_name == method_name
    )
    return watcher_registry_key(spec.application_id, spec.owner_model_id, method_name, name)


def _fake_vector_backend() -> object:
    return object()


@dataclass
class _SessionLedger:
    sessions: list["_TrackedSession"] = field(default_factory=list)
    commits: int = 0
    rollbacks: int = 0
    closes: int = 0
    exit_types: list[type[BaseException] | None] = field(default_factory=list)
    _lock: Lock = field(default_factory=Lock)

    def increment(self, field_name: str) -> None:
        with self._lock:
            setattr(self, field_name, int(getattr(self, field_name)) + 1)

    def record_exit(self, exc_type: type[BaseException] | None) -> None:
        with self._lock:
            self.exit_types.append(exc_type)

    def clear(self) -> None:
        with self._lock:
            self.sessions.clear()
            self.commits = 0
            self.rollbacks = 0
            self.closes = 0
            self.exit_types.clear()


class _TrackedSession:
    def __init__(self, inner: Any, ledger: _SessionLedger) -> None:
        self._inner = inner
        self._ledger = ledger
        ledger.sessions.append(self)

    def commit(self) -> Any:
        _transaction_events.append("commit")
        self._ledger.increment("commits")
        return self._inner.commit()

    def rollback(self) -> Any:
        self._ledger.increment("rollbacks")
        return self._inner.rollback()

    def close(self) -> Any:
        self._ledger.increment("closes")
        return self._inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _TrackedSessionContext:
    def __init__(self, session_local: Any, ledger: _SessionLedger) -> None:
        self._session_local = session_local
        self._ledger = ledger
        self._session: _TrackedSession | None = None

    def __enter__(self) -> _TrackedSession:
        self._session = _TrackedSession(self._session_local(), self._ledger)
        return self._session

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: Any,
    ) -> bool:
        self._ledger.record_exit(exc_type)
        assert self._session is not None
        self._session.close()
        return False


def _tracked_database() -> tuple[Any, _SessionLedger]:
    database = testing_database_for([ManagedPrivateProbe])
    runtime = database.build()
    ledger = _SessionLedger()

    def session_factory() -> _TrackedSessionContext:
        return _TrackedSessionContext(runtime.session_local, ledger)

    database._runtime = replace(runtime, session_factory=session_factory)
    return database, ledger


def _runtime(tmp_path: Path) -> tuple[Stackemic, _SessionLedger, object]:
    database, ledger = _tracked_database()
    vector_backend = _fake_vector_backend()
    app = Stackemic(
        "managed-private-tests",
        stacks=[Stack(ManagedPrivateProbe), ManualCommitRoutes],
        database=database,
        mode="dev",
        runtime_tools="dev",
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False}},
    )
    app.__dict__["vector_backend"] = vector_backend
    ledger.clear()
    return app, ledger, vector_backend


def _run_framework_callback(app: Stackemic, call: Any, **payload: Any) -> Any:
    return app._managed_execution.run_callable(call, payload)


async def _invoke_framework_callback(app: Stackemic, call: Any, **payload: Any) -> Any:
    return await app._managed_execution.invoke_callable(call, payload)


@pytest.fixture(autouse=True)
def _reset_managed_contexts() -> None:
    _callback_runs.clear()
    _transaction_events.clear()
    _stream_observations.clear()
    _watcher_observations.clear()
    Session.clear()
    Vectors.clear()
    clear_current_endpoint_context()
    yield
    Session.clear()
    Vectors.clear()
    clear_current_endpoint_context()


@pytest.mark.integration
def test_private_execution_is_strictly_lifespan_gated(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with pytest.raises(RuntimeError, match="lifespan|active|running"):
        _run_framework_callback(app, ManagedPrivateProbe.succeed, value="before")

    with TestClient(app.app):
        ledger.clear()
        result = _run_framework_callback(app, ManagedPrivateProbe.succeed, value="during")
        assert result["value"] == "during"

    with pytest.raises(RuntimeError, match="lifespan|active|running"):
        _run_framework_callback(app, ManagedPrivateProbe.succeed, value="after")


@pytest.mark.integration
def test_private_request_contract_is_not_reinspected_per_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _, _ = _runtime(tmp_path)

    def fail_reinspection(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("private handler signature was inspected during invocation")

    monkeypatch.setattr(payload_module, "callable_input_contract", fail_reinspection)
    with TestClient(app.app):
        assert (
            _run_framework_callback(
                app,
                ManagedPrivateProbe.succeed,
                value="compiled",
            )["value"]
            == "compiled"
        )


@pytest.mark.integration
def test_authored_stack_private_methods_are_mounted_but_never_public(
    tmp_path: Path,
) -> None:
    app = Stackemic(
        "managed-authored-private-tests",
        stacks=[ManagedPrivateSurface],
        database=testing_database_for([ManagedPrivateSurface]),
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False}},
    )

    assert set(ManagedPrivateSurface.get_private_methods()) == {"ping"}
    assert all(
        route.owner != "ManagedPrivateSurface" or route.method_name != "ping"
        for route in app.config.iter_routes()
    )
    with TestClient(app.app):
        assert (
            _run_framework_callback(app, ManagedPrivateSurface.ping, value="mounted") == "mounted"
        )


@pytest.mark.integration
def test_private_success_commits_once_and_failure_rolls_back_once(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        result = _run_framework_callback(app, ManagedPrivateProbe.succeed, value="ok")
        assert result["value"] == "ok"
        assert ledger.commits == 1
        assert ledger.rollbacks == 0
        assert ledger.closes == 1
        assert ledger.exit_types == [None]

        ledger.clear()
        with pytest.raises(ValueError, match="explode"):
            _run_framework_callback(app, ManagedPrivateProbe.fail, message="explode")
        assert ledger.commits == 0
        assert ledger.rollbacks == 1
        assert ledger.closes == 1
        assert ledger.exit_types == [ValueError]


@pytest.mark.integration
def test_private_binds_session_vectors_and_request_context_then_restores_callers(
    tmp_path: Path,
) -> None:
    app, ledger, vector_backend = _runtime(tmp_path)
    outer_session = object()
    outer_vectors = object()
    outer_endpoint = EndpointContext(
        app=None,
        request=None,
        route_spec=RouteSpec(
            id="outer",
            owner="Outer",
            path="/outer",
            http_method="PRIVATE",
            method_name="outer",
        ),
    )

    async def invoke() -> dict[str, Any]:
        Session.bind(outer_session)
        Vectors.bind(outer_vectors)
        set_current_endpoint_context(outer_endpoint)
        try:
            result = await _invoke_framework_callback(
                app,
                ManagedPrivateProbe.succeed,
                value="bound",
            )
            assert Session.get() is outer_session
            assert Vectors.get() is outer_vectors
            assert get_current_endpoint_context() is outer_endpoint
            with pytest.raises(ValueError, match="bound failure"):
                await _invoke_framework_callback(
                    app,
                    ManagedPrivateProbe.fail,
                    message="bound failure",
                )
            assert Session.get() is outer_session
            assert Vectors.get() is outer_vectors
            assert get_current_endpoint_context() is outer_endpoint
            return result
        finally:
            Session.clear()
            Vectors.clear()
            clear_current_endpoint_context()

    with TestClient(app.app):
        ledger.clear()
        result = asyncio.run(invoke())

    assert result["session"] in ledger.sessions
    assert result["vectors"] is vector_backend
    assert result["endpoint_context"] is not outer_endpoint
    assert result["transaction"] is not None


@pytest.mark.integration
def test_sync_private_uses_app_portal_inside_a_running_event_loop(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    async def invoke_sync_facade() -> str:
        asyncio.get_running_loop()
        return _run_framework_callback(
            app,
            ManagedPrivateProbe.succeed,
            value="portal",
        )["value"]

    with TestClient(app.app):
        ledger.clear()
        assert asyncio.run(invoke_sync_facade()) == "portal"
        assert ledger.commits == 1


@pytest.mark.integration
def test_concurrent_sync_private_calls_are_context_isolated(
    tmp_path: Path,
) -> None:
    app, ledger, vector_backend = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(
                executor.map(
                    lambda index: _run_framework_callback(
                        app,
                        ManagedPrivateProbe.concurrent,
                        label=f"call-{index}",
                    ),
                    range(8),
                )
            )

    assert {result["label"] for result in results} == {f"call-{index}" for index in range(8)}
    assert len({id(result["session"]) for result in results}) == 8
    assert all(result["session"] is result["session_after"] for result in results)
    assert all(result["endpoint"] is result["endpoint_after"] for result in results)
    assert all(result["vectors"] is vector_backend for result in results)
    assert ledger.commits == 8
    assert ledger.rollbacks == 0


@pytest.mark.integration
def test_lifespan_shutdown_drains_in_flight_private_work(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)
    lifespan = build_lifespan_context(app)(app.app)
    started = Event()
    release = Event()

    with anyio.from_thread.start_blocking_portal(backend="asyncio") as lifecycle_portal:
        lifecycle_portal.call(lifespan.__aenter__)
        ledger.clear()
        with ThreadPoolExecutor(max_workers=2) as executor:
            invocation = executor.submit(
                _run_framework_callback,
                app,
                ManagedPrivateProbe.wait_for_release,
                started=started,
                release=release,
            )
            assert started.wait(timeout=2)
            shutdown = executor.submit(
                lifecycle_portal.call,
                lifespan.__aexit__,
                None,
                None,
                None,
            )
            assert not shutdown.done()
            release.set()
            assert invocation.result(timeout=2) == "released"
            shutdown.result(timeout=2)

    assert ledger.commits == 1
    assert ledger.rollbacks == 0


@pytest.mark.integration
def test_private_file_watcher_uses_real_managed_execution_scope(
    tmp_path: Path,
) -> None:
    watched = tmp_path / "managed-watcher.json"
    watched.write_text('{"revision": 1}', encoding="utf-8")
    app, ledger, vector_backend = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        _watcher_observations.clear()
        handle = app._watcher_registry.require(_watcher_key(app, "watched_reload"))
        assert handle.snapshot().current == {"revision": 1}

        watched.write_text('{"revision": 2}', encoding="utf-8")
        app._watcher_registry.poll_all()

        assert len(_watcher_observations) == 1
        observation = _watcher_observations[0]
        assert observation["session"] in ledger.sessions
        assert observation["vectors"] is vector_backend
        assert observation["endpoint"] is observation["self"]
        assert observation["transaction"] is observation["self"].transaction
        assert observation["event"] == {"revision": 2}
        assert ledger.commits == 1
        assert ledger.rollbacks == 0
        assert ledger.closes == 1


@pytest.mark.integration
def test_private_transaction_callback_runs_exactly_once_before_commit(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        assert _run_framework_callback(app, ManagedPrivateProbe.defer, label="one") == "one"
        assert _callback_runs == ["one"]
        assert ledger.commits == 1


@pytest.mark.integration
def test_transaction_callback_stays_on_managed_session_thread(tmp_path: Path) -> None:
    app, _, _ = _runtime(tmp_path)

    with TestClient(app.app):
        result = _run_framework_callback(app, ManagedPrivateProbe.callback_thread)

    assert result["callbacks"] == [result["handler"]]


@pytest.mark.integration
def test_transaction_callbacks_are_fifo_bound_and_fail_fast_with_rollback(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        with pytest.raises(RuntimeError, match="callback failed"):
            _run_framework_callback(app, ManagedPrivateProbe.callbacks_fail_fast)

    assert _callback_runs == ["first:True", "failed"]
    assert ledger.commits == 0
    assert ledger.rollbacks == 1
    assert ledger.closes == 1


@pytest.mark.integration
def test_authored_commit_runs_root_transaction_callbacks_once(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        result = _run_framework_callback(app, ManagedPrivateProbe.manual_commit_commits_at_once)
        assert result == "deferred"

    assert _callback_runs == ["after-authored-commit"]
    assert ledger.commits == 2
    assert ledger.rollbacks == 0


@pytest.mark.integration
def test_explicit_transaction_owner_runs_callbacks_then_commits_and_persists(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        assert (
            _run_framework_callback(
                app,
                ManualCommitRoutes.explicit_commit,
                label="root",
                callback_label="callback-row",
            )
            == "root"
        )
        assert ledger.commits == 2
        assert ledger.rollbacks == 0
        assert _transaction_events == ["callback", "commit", "commit"]
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == [
            "callback-row",
            "root",
        ]
        assert ledger.commits == 2


@pytest.mark.integration
def test_route_without_explicit_commit_commits_at_return(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        assert (
            _run_framework_callback(
                app,
                ManualCommitRoutes.no_explicit_commit,
                label="uncommitted",
            )
            == "uncommitted"
        )
        assert ledger.commits == 1
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == ["uncommitted"]


@pytest.mark.integration
def test_nested_commit_is_deferred_and_root_failure_rolls_back_all_writes(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        with pytest.raises(StackemicError, match="root failed"):
            _run_framework_callback(
                app,
                ManualCommitRoutes.root_calls_nested_then_fails,
                label="nested",
            )
        assert ledger.commits == 0
        assert ledger.rollbacks == 1
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == []


@pytest.mark.integration
def test_explicit_root_checkpoint_survives_later_failure(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        with pytest.raises(StackemicError, match="after checkpoint"):
            _run_framework_callback(
                app,
                ManualCommitRoutes.checkpoint_then_fail,
                checkpoint="checkpoint",
                pending="pending",
            )
        assert ledger.commits == 1
        assert ledger.rollbacks == 1
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == ["checkpoint"]


@pytest.mark.integration
def test_root_endpoint_keeps_using_the_session_after_an_explicit_commit(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        assert _run_framework_callback(
            app,
            ManualCommitRoutes.commit_then_continue,
            first="first",
            second="second",
        ) == ["first", "second"]
        assert ledger.commits == 2
        assert ledger.rollbacks == 0
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == [
            "first",
            "second",
        ]


@pytest.mark.integration
def test_top_level_private_commit_commits_at_once(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        result = _run_framework_callback(
            app,
            ManagedPrivateProbe.commit_in_steps,
            first="a",
            second="b",
        )
        assert result == "b"
        assert _transaction_events == ["commit", "after-first-commit", "commit"]
        assert ledger.commits == 2
        assert ledger.rollbacks == 0
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == ["a", "b"]


@pytest.mark.integration
def test_sync_private_commit_happens_inside_the_handler(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)
    started = Event()
    release = Event()

    with TestClient(app.app):
        ledger.clear()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                _run_framework_callback,
                app,
                ManagedPrivateProbe.commit_then_park,
                label="x",
                started=started,
                release=release,
            )
            assert started.wait(timeout=10)
            assert ledger.commits == 1

            release.set()
            assert future.result(timeout=10) == "x"
        assert ledger.commits == 2


@pytest.mark.integration
def test_private_commit_then_failure_keeps_first_write_and_rolls_back_second(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        with pytest.raises(RuntimeError, match="after commit"):
            _run_framework_callback(
                app,
                ManagedPrivateProbe.commit_then_fail,
                first="first",
                second="second",
            )
        assert ledger.commits == 1
        assert ledger.rollbacks == 1
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == ["first"]


@pytest.mark.integration
def test_nested_private_commit_flushes_and_root_failure_rolls_it_back(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        with pytest.raises(RuntimeError, match="root failed"):
            _run_framework_callback(
                app,
                ManagedPrivateProbe.calls_nested_commit_then_fails,
                label="nested",
            )
        assert ledger.commits == 0
        assert ledger.rollbacks == 1
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == []


@pytest.mark.integration
def test_private_transaction_callbacks_run_once_across_two_commits(tmp_path: Path) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        result = _run_framework_callback(app, ManagedPrivateProbe.commit_with_callbacks)
        assert result == "done"
        assert _callback_runs == ["before-first-commit", "before-second-commit"]
        assert ledger.commits == 2


@pytest.mark.integration
def test_async_private_commit_commits_at_once_and_runs_async_callbacks_once(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    async def invoke() -> str:
        return await _invoke_framework_callback(
            app,
            ManagedPrivateProbe.commit_in_steps_async,
            first="a",
            second="b",
        )

    with TestClient(app.app):
        ledger.clear()
        assert asyncio.run(invoke()) == "b"
        assert _callback_runs == ["async-callback"]
        assert _transaction_events == ["commit", "after-first-commit", "commit"]
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == ["a", "b"]


@pytest.mark.integration
def test_watch_method_commit_follows_the_private_rule(tmp_path: Path) -> None:
    watched = tmp_path / "managed-watcher-commit.json"
    watched.write_text('{"revision": 1}', encoding="utf-8")
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        handle = app._watcher_registry.require(_watcher_key(app, "watched_commit_in_steps"))
        assert handle.snapshot().current == {"revision": 1}

        watched.write_text('{"revision": 2}', encoding="utf-8")
        app._watcher_registry.poll_all()

        assert ledger.commits == 2
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == [
            "watch-first",
            "watch-second",
        ]


@pytest.mark.integration
def test_private_stream_commit_is_real_and_final_commit_follows_completion(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    async def consume() -> list[int]:
        stream = await _invoke_framework_callback(app, ManagedPrivateProbe.stream_commit_in_steps)
        return [value async for value in stream]

    with TestClient(app.app):
        ledger.clear()
        assert asyncio.run(consume()) == [0]
        assert ledger.commits == 2
        assert _run_framework_callback(app, ManualCommitRoutes.persisted_labels) == [
            "stream-first",
            "stream-second",
        ]


@pytest.mark.integration
def test_nested_private_calls_reuse_the_root_transaction_but_top_level_calls_do_not(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    with TestClient(app.app):
        ledger.clear()
        nested = _run_framework_callback(
            app,
            ManagedPrivateProbe.nested_root,
            label="nested",
        )
        assert nested["root_session"] is nested["leaf_session"]
        assert ledger.commits == 1
        assert len(ledger.sessions) == 1

        standalone = _run_framework_callback(
            app,
            ManagedPrivateProbe.nested_leaf,
            label="standalone",
        )
        assert standalone["session"] is not nested["root_session"]
        assert ledger.commits == 2
        assert len(ledger.sessions) == 2


@pytest.mark.integration
def test_private_stream_holds_scope_until_completion_then_commits_callbacks(
    tmp_path: Path,
) -> None:
    app, ledger, vector_backend = _runtime(tmp_path)

    async def consume() -> list[int]:
        stream = await _invoke_framework_callback(app, ManagedPrivateProbe.stream_values)
        assert ledger.commits == 0
        return [value async for value in stream]

    with TestClient(app.app):
        ledger.clear()
        assert asyncio.run(consume()) == [0, 1]

    assert ledger.commits == 1
    assert ledger.rollbacks == 0
    assert ledger.closes == 1
    assert _callback_runs == ["stream-finished"]
    assert len(_stream_observations) == 2
    assert all(observation["session"] in ledger.sessions for observation in _stream_observations)
    assert all(observation["vectors"] is vector_backend for observation in _stream_observations)
    assert all(
        observation["endpoint"] is observation["self"] for observation in _stream_observations
    )
    assert all(
        observation["transaction"] is observation["self"].transaction
        for observation in _stream_observations
    )


@pytest.mark.integration
def test_private_stream_failure_and_close_roll_back_without_callbacks(
    tmp_path: Path,
) -> None:
    app, ledger, _ = _runtime(tmp_path)

    async def consume_failure() -> None:
        stream = await _invoke_framework_callback(
            app,
            ManagedPrivateProbe.stream_values,
            fail_after_first=True,
        )
        async for _value in stream:
            pass

    async def close_early() -> None:
        stream = await _invoke_framework_callback(app, ManagedPrivateProbe.stream_values)
        assert await anext(stream) == 0
        await stream.aclose()

    with TestClient(app.app):
        ledger.clear()
        with pytest.raises(RuntimeError, match="stream failed"):
            asyncio.run(consume_failure())
        assert ledger.commits == 0
        assert ledger.rollbacks == 1
        assert ledger.closes == 1
        assert _callback_runs == []

        ledger.clear()
        _stream_observations.clear()
        asyncio.run(close_early())
        assert ledger.commits == 0
        assert ledger.rollbacks == 1
        assert ledger.closes == 1
        assert _callback_runs == []


@pytest.mark.integration
def test_private_operations_never_enter_http_config_or_generated_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    app, ledger, _ = _runtime(tmp_path)

    assert app._managed_execution.private_registry is not app.config
    assert ManagedPrivateProbe.get_http_methods() == {}
    assert all(route.owner != "ManagedPrivateProbe" for route in app.config.iter_routes())

    ledger.clear()
    summary = app.sync()
    artifact = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    assert all(
        endpoint.get("id") != "ManagedPrivateProbe.succeed"
        and endpoint.get("id") != "ManagedPrivateProbe.stream_values"
        for endpoint in artifact["endpoints"].values()
    )
    assert all(
        method.get("endpoint_id")
        not in {
            "ManagedPrivateProbe.succeed",
            "ManagedPrivateProbe.stream_values",
        }
        for stack in artifact["stacks"].values()
        for method in stack.get("methods", {}).values()
    )
