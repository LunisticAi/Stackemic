"""Process entry point that owns one assembled installed Stackemic application."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import sys
import time
import traceback
import uuid
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from typing import Any, Callable, Sequence, cast

import psutil

from stackemic._threads import isolated_thread
from stackemic.adapters.sdk import APPLICATION_CONTEXT_ENVIRONMENT_KEYS
from stackemic.runtime.internal.devtools import (
    register_installed_runtime,
    unregister_installed_runtime,
)
from stackemic.runtime.internal.installed_runtime import (
    bind_installed_runtime,
    release_installed_runtime,
)
from stackemic.runtime.serve.lifecycle import (
    PreviousExit,
    RuntimeLifecycle,
    RuntimeStartEvent,
    StartReason,
    StopReason,
)
from stackemic.runtime.services.schema_management.attestation import build_schema_attestation
from stackemic.runtime.services.schema_management.target import (
    process_database_files,
    sqlite_database_path,
)
from stackemic.security.files import read_private_file

from .app_registry import load_installed_application
from .asgi import ApplicationRuntimeASGI
from .cli_scheduler import WorkspaceCliScheduler
from .cli_workers import CliWorkerPool, run_service_operation
from .coordination import StartupCoordinator, StartupFailureScope, StartupRole
from .database_owner import DatabaseOwnedError, own_databases
from .detached_service import DETACH_SIGNAL_ENVIRONMENT_KEY
from .disabled import (
    APPLICATION_RUNTIME_DISABLED,
    ApplicationRuntimeDisabled,
    raise_if_disabled,
)
from .endpoint import RuntimeEndpointError, bind_runtime_endpoint
from .environment_file import stored_environment
from .generation import (
    GenerationRecord,
    GenerationState,
    read_generation_record,
    write_generation_record,
)
from .identity import (
    APPLICATION_RUNTIME_API_VERSION,
    application_runtime_identity,
    runtime_identity_fingerprint,
)
from .listeners import ASGIListenerManager
from .maintenance import MaintenanceLeaseError, acquire_maintenance_lease
from .paths import (
    RUNTIME_PROFILE_ENVIRONMENT_KEY,
    canonical_app_name,
    runtime_database_file,
    runtime_generation_file,
    runtime_home,
    runtime_profile,
    service_info_file,
    service_lock_file,
    service_log_file,
    startup_error_file,
)
from .service_lock import ServiceLock
from .shutdown import RuntimeStop, build_runtime_server
from .startup_cause import describe_startup_cause
from .startup_progress import record_startup_phase
from .supervision import SupervisorError, consume_startup_request, read_environment_file


class _LifespanFailureCapture:
    """Retain an ASGI lifespan failure message after Uvicorn consumes it.

    ``on_startup`` runs when Uvicorn delivers the lifespan startup event.
    """

    def __init__(self, app: Any, *, on_startup: Any = None) -> None:
        self.app = app
        self.on_startup = on_startup
        self.startup_failure_message: str | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def observe(*args: Any, **kwargs: Any) -> Any:
            message = await receive(*args, **kwargs)
            if (
                self.on_startup is not None
                and isinstance(message, dict)
                and message.get("type") == "lifespan.startup"
            ):
                self.on_startup()
            return message

        async def capture(message: Any) -> None:
            if isinstance(message, dict) and message.get("type") == "lifespan.startup.failed":
                detail = message.get("message")
                self.startup_failure_message = (
                    detail
                    if isinstance(detail, str) and detail
                    else "ASGI lifespan startup failed without a terminal cause."
                )
            await send(message)

        if scope.get("type") == "lifespan":
            await self.app(scope, observe, capture)
        else:
            await self.app(scope, receive, capture)


def _service_lock_held(home: Path, *, wait_seconds: float = 1.0) -> bool:
    """Report whether another runtime holds the service lock.

    A runtime takes the maintenance lease just before the service lock, so the
    probe waits briefly to cover that gap.
    """

    deadline = time.monotonic() + wait_seconds
    probe = ServiceLock(service_lock_file(home))
    while True:
        if probe.is_held():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _signal_detacher() -> None:
    """Tell the detaching launcher that this runtime finished its lock phase."""

    value = os.environ.pop(DETACH_SIGNAL_ENVIRONMENT_KEY, None)
    if value is None:
        return
    try:
        descriptor = int(value)
    except ValueError:
        return
    try:
        os.write(descriptor, b"1")
    except OSError:
        pass
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            directory_descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def _remove_owned_service_info(path: Path, runtime_id: str) -> None:
    try:
        payload = json.loads(
            read_private_file(
                path,
                max_bytes=64 * 1024,
                subject="application runtime service metadata",
            )
        )
    except (RuntimeError, UnicodeDecodeError, json.JSONDecodeError):
        return
    if isinstance(payload, dict) and payload.get("runtime_id") == runtime_id:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _record_generation(
    path: Path,
    state: GenerationState,
    *,
    runtime: ApplicationRuntimeASGI,
    lifecycle: RuntimeLifecycle,
    stop: RuntimeStop,
    process_started_at: float,
) -> None:
    write_generation_record(
        path,
        GenerationRecord(
            runtime_id=runtime.runtime_id,
            state=state,
            pid=os.getpid(),
            process_started_at=process_started_at,
            stop_reason=lifecycle.stop_reason,
            cancelled_requests=runtime.cancelled_requests,
            forced=stop.forced,
        ),
    )


def _start_event(
    *,
    app_name: str,
    runtime_id: str,
    supervised: bool,
    requested: bool,
    previous: GenerationRecord | None,
) -> RuntimeStartEvent:
    """Derive why this generation starts from its launch mode and the previous exit.

    A previous generation that recorded no ``stopped`` state ended without
    finishing its stop: the process crashed or was killed.
    """

    previous_exit: PreviousExit | None = None
    if previous is not None:
        previous_exit = "clean" if previous.state == "stopped" else "crash"
    reason: StartReason
    if (
        previous_exit == "clean"
        and previous is not None
        and previous.stop_reason == "upgrade_handoff"
    ):
        reason = "upgrade"
    elif not supervised:
        reason = "client"
    elif requested:
        reason = "supervisor_request"
    elif previous_exit == "crash":
        reason = "crash_restart"
    else:
        reason = "supervisor_autostart"
    return RuntimeStartEvent(
        reason=reason,
        app_name=app_name,
        runtime_id=runtime_id,
        previous_runtime_id=None if previous is None else previous.runtime_id,
        previous_exit=previous_exit,
    )


def _record_startup_error(
    error_path: Path,
    *,
    app_name: str,
    startup_attempt_id: str,
    code: str,
    exc: BaseException,
) -> dict[str, Any]:
    """Record a terminal startup failure and print its traceback to the service log."""

    cause = describe_startup_cause(exc)
    traceback.print_exception(exc, file=sys.stderr)
    sys.stderr.flush()
    _atomic_write_json(
        error_path,
        {
            "source": "stackemic-application-runtime",
            "app_name": app_name,
            "startup_attempt_id": startup_attempt_id,
            "code": code,
            "message": str(exc),
            "recorded_at": time.time(),
            "type": type(exc).__name__,
            "cause": cause,
        },
    )
    return cause


def _redirect_output_to_log(path: Path) -> None:
    """Send this process's stdout and stderr to the private runtime service log."""

    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(path, flags, 0o600)
    os.chmod(path, 0o600)
    for target in (1, 2):
        try:
            os.dup2(descriptor, target)
        except OSError:
            pass
    stream = os.fdopen(descriptor, "a", encoding="utf-8", buffering=1)
    sys.stdout = stream
    sys.stderr = stream


def _wait_until_started(server: Any, *, poll_interval: float = 0.05) -> bool:
    """Wait until Uvicorn accepts connections; ``False`` when the server exits first."""

    while not getattr(server, "started", False):
        if getattr(server, "should_exit", False):
            return False
        time.sleep(poll_interval)
    return True


def _publish_readiness(
    server: Any,
    record_phase: Any,
    coordinator: StartupCoordinator | None,
    generation: str | None,
    endpoint: dict[str, Any],
    *,
    poll_interval: float = 0.05,
) -> None:
    """Register the runtime for dev discovery and publish it as ready once Uvicorn serves."""

    if not _wait_until_started(server, poll_interval=poll_interval):
        return
    register_installed_runtime()
    record_phase("ready")
    if coordinator is None or generation is None:
        return
    try:
        coordinator.publish_ready(generation, endpoint)
    except RuntimeError:
        return


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stackemic-application-runtime")
    parser.add_argument("--app", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--startup-attempt")
    mode.add_argument("--supervised", action="store_true")
    parser.add_argument("--environment-file", type=Path)
    parser.add_argument("--profile")
    parsed = parser.parse_args(argv)
    if parsed.environment_file is not None and not parsed.supervised:
        parser.error("--environment-file requires --supervised")

    try:
        app_name = canonical_app_name(parsed.app)
    except ValueError as exc:
        parser.error(str(exc))
    if parsed.profile is not None:
        os.environ[RUNTIME_PROFILE_ENVIRONMENT_KEY] = parsed.profile
    home = runtime_home(app_name)
    if parsed.supervised:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        home.chmod(0o700)
        _redirect_output_to_log(service_log_file(home))
        startup_request = consume_startup_request(home)
        startup_attempt_id = (
            str(uuid.uuid4()) if startup_request is None else startup_request.startup_attempt_id
        )
    else:
        startup_request = None
        try:
            startup_attempt_id = str(uuid.UUID(parsed.startup_attempt))
        except (ValueError, AttributeError) as exc:
            parser.error(f"startup attempt must be a canonical UUID: {exc}")
        if startup_attempt_id != parsed.startup_attempt:
            parser.error("startup attempt must be a canonical UUID")
    error_path = startup_error_file(home)
    info_path = service_info_file(home)
    database_path = runtime_database_file(home)
    generation_path = runtime_generation_file(home)
    try:
        startup_lease = acquire_maintenance_lease(app_name, timeout_seconds=0.0)
    except MaintenanceLeaseError as exc:
        if _service_lock_held(home):
            # Another runtime holds the lease for its own startup: this start
            # lost the race, exactly like a lost service lock.
            _signal_detacher()
            return 0
        _record_startup_error(
            error_path,
            app_name=app_name,
            startup_attempt_id=startup_attempt_id,
            code="application_runtime_maintenance_unavailable",
            exc=exc,
        )
        return 1
    try:
        # Under the lease: the disable command writes its marker, stops the runtime, and then
        # takes the lease, so a start sees the marker here or the command sees the start.
        raise_if_disabled(app_name, runtime_profile(app_name))
    except ApplicationRuntimeDisabled as exc:
        startup_lease.release()
        _record_startup_error(
            error_path,
            app_name=app_name,
            startup_attempt_id=startup_attempt_id,
            code=APPLICATION_RUNTIME_DISABLED,
            exc=exc,
        )
        # The user asked for this state: no supervisor may restart it or report a failed unit.
        return 0
    lock: ServiceLock | None = None
    try:
        lock = ServiceLock(service_lock_file(home))
        # An observer briefly takes this lock to probe liveness. Wait through
        # that transient ownership before concluding another service won.
        lock_acquired = lock.acquire(timeout_seconds=1.0)
    except Exception:
        try:
            startup_lease.release()
        finally:
            if lock is not None:
                lock.release()
        raise

    def record_phase(phase: str) -> None:
        # Progress is diagnostic: a disk error must not stop the startup it describes.
        try:
            record_startup_phase(
                home, app_name=app_name, startup_attempt_id=startup_attempt_id, phase=phase
            )
        except OSError as exc:
            print(f"stackemic runtime startup: cannot record {phase}: {exc}", file=sys.stderr)

    if lock_acquired:
        # Publish ownership before the detacher exits, so its launcher can tell its own
        # starting runtime from a crash.
        record_phase("lock_acquired")
    _signal_detacher()
    if not lock_acquired:
        try:
            startup_lease.release()
        finally:
            if lock is not None:
                lock.release()
        return 0
    assert lock is not None
    coordinator: StartupCoordinator | None = None
    supervised_generation: str | None = None
    bound_socket = None
    listeners = None
    runtime = None
    runtime_id: str | None = None
    lifecycle = None
    stop: RuntimeStop | None = None
    record: Callable[[GenerationState], None] | None = None
    generation_started = False
    owned_databases: ExitStack | None = None
    try:
        if parsed.supervised:
            coordinator = StartupCoordinator(app_name)
            decision = coordinator.coordinate(timeout_seconds=5.0)
            if decision.role is StartupRole.OWNER:
                supervised_generation = decision.record.generation
        os.chdir(home)
        for name in APPLICATION_CONTEXT_ENVIRONMENT_KEYS:
            os.environ.pop(name, None)
        for stale in (error_path, info_path, database_path):
            try:
                stale.unlink()
            except FileNotFoundError:
                pass
        if parsed.environment_file is not None:
            # The unit names the profile, and it already chose this runtime home.
            environment = read_environment_file(parsed.environment_file)
            environment.pop(RUNTIME_PROFILE_ENVIRONMENT_KEY, None)
            os.environ.update(environment)
        elif not parsed.supervised:
            os.environ.update(stored_environment(app_name, home))
        previous_generation = read_generation_record(generation_path)

        record_phase("app_import_started")
        stackemic = load_installed_application(app_name)
        record_phase("app_import_finished")
        databases = process_database_files(stackemic)
        if databases:
            # One runtime at most uses each database, whatever its profile. Take the database of
            # the application and of each preserve child before anything reads one (schema
            # attestation, lifespan startup) and keep them to the exit.
            owned_databases = own_databases(
                databases,
                application=app_name,
                profile=runtime_profile(app_name),
                runtime_home=home,
            )
        database = sqlite_database_path(stackemic)
        if database is not None:
            _atomic_write_json(database_path, {"database": str(database), "pid": os.getpid()})
        if getattr(stackemic, "app", None) is None:
            raise TypeError(
                f"Installed app '{app_name}' does not expose a primary ASGI application."
            )
        lifecycle = getattr(stackemic, "_lifecycle", None)
        if not isinstance(lifecycle, RuntimeLifecycle):
            raise TypeError(
                f"Installed app '{app_name}' must be a Stackemic application with start/stop hooks."
            )

        try:
            import uvicorn
        except ImportError as exc:
            raise RuntimeError(
                "uvicorn is required for the persistent Stackemic application runtime."
            ) from exc

        bound_socket = bind_runtime_endpoint(home)
        port = int(bound_socket.getsockname()[1])
        base_url = f"http://127.0.0.1:{port}"
        bind_installed_runtime(base_url)
        token = secrets.token_urlsafe(32)
        runtime_identity = application_runtime_identity(app_name)
        runtime_fingerprint = runtime_identity_fingerprint(runtime_identity)
        artifact_identity = str(runtime_identity["artifact_identity"])
        schema_attestation = build_schema_attestation(stackemic)
        process_started_at = float(psutil.Process(os.getpid()).create_time())
        listeners = ASGIListenerManager.from_environment()

        def request_shutdown(reason: str) -> None:
            runtime_stop.request(cast(StopReason, reason))

        cli_scheduler = WorkspaceCliScheduler.from_environment()
        runtime = ApplicationRuntimeASGI(
            stackemic=stackemic,
            app_name=app_name,
            runtime_identity=runtime_identity,
            runtime_fingerprint=runtime_fingerprint,
            artifact_identity=artifact_identity,
            schema_attestation=schema_attestation,
            process_started_at=process_started_at,
            token=token,
            base_url=base_url,
            request_shutdown=request_shutdown,
            acquire_asgi_listener=listeners.acquire,
            heartbeat_asgi_listener=listeners.heartbeat,
            release_asgi_listener=listeners.release,
            asgi_listeners=listeners.snapshot,
            draining_asgi_listeners=listeners.draining,
            cli_scheduler=cli_scheduler,
            # Worker processes inherit the scrubbed environment and runtime
            # directory prepared above, then load the same installed app.
            cli_runner=CliWorkerPool(
                app_name=app_name,
                loader=partial(load_installed_application, app_name),
                max_workers=cli_scheduler.max_running,
                application=stackemic,
                operations=partial(run_service_operation, stackemic),
            ),
        )
        runtime_id = runtime.runtime_id
        application_runtime = runtime

        def mark_stopping() -> None:
            application_runtime.mark_stopping()
            if record is None:
                return
            try:
                record("stopping")
            except OSError as exc:
                print(f"stackemic runtime stop: cannot record stopping: {exc}", file=sys.stderr)

        def abandon() -> None:
            # The event loop cannot close: end what the generation owns, then exit.
            application_runtime.abandon_open_requests()
            steps: list[Callable[[], Any]] = [
                application_runtime.shutdown_cli_scheduler,
                unregister_installed_runtime,
                partial(_remove_owned_service_info, info_path, runtime_id),
            ]
            if record is not None:
                steps.append(partial(record, "stopped"))
            for step in steps:
                try:
                    step()
                except Exception as exc:  # noqa: BLE001 - the process exits next
                    print(f"stackemic runtime stop: cleanup failed: {exc}", file=sys.stderr)

        stop = RuntimeStop(lifecycle=lifecycle, on_stopping=mark_stopping, on_abandon=abandon)
        runtime_stop = stop
        # A durable-job runtime that fails cannot restart: it stops this generation.
        lifecycle.bind_host_stop(stop.request)
        lifecycle.bind_start(
            _start_event(
                app_name=app_name,
                runtime_id=runtime_id,
                supervised=parsed.supervised,
                requested=startup_request is not None and startup_request.by_client,
                previous=previous_generation,
            )
        )
        lifespan_capture = _LifespanFailureCapture(
            runtime, on_startup=partial(record_phase, "lifespan_started")
        )
        config = uvicorn.Config(
            lifespan_capture,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="on",
            proxy_headers=False,
            # Open requests get this long to end once a stop begins; the rest are cancelled.
            timeout_graceful_shutdown=float(getattr(stackemic, "shutdown_timeout_seconds", 5.0)),
        )
        server = build_runtime_server(config, stop)
        listeners.attach(server)
        _atomic_write_json(
            info_path,
            {
                "source": "stackemic-application-runtime",
                "api_version": APPLICATION_RUNTIME_API_VERSION,
                "app_name": app_name,
                "runtime_identity": runtime_identity,
                "runtime_fingerprint": runtime_fingerprint,
                "artifact_identity": artifact_identity,
                "runtime_id": runtime.runtime_id,
                "pid": os.getpid(),
                "process_started_at": process_started_at,
                "url": base_url,
                "token": token,
                "schema_attestation": schema_attestation,
            },
        )

        isolated_thread(
            _publish_readiness,
            server,
            record_phase,
            coordinator,
            supervised_generation,
            {
                "runtime_id": runtime.runtime_id,
                "runtime_fingerprint": runtime_fingerprint,
                "artifact_identity": artifact_identity,
                "pid": os.getpid(),
                "process_started_at": process_started_at,
                "url": base_url,
            },
            name="stackemic-runtime-readiness",
        ).start()
        record = partial(
            _record_generation,
            generation_path,
            runtime=runtime,
            lifecycle=lifecycle,
            stop=stop,
            process_started_at=process_started_at,
        )
        record("running")
        generation_started = True

        def handle_signal(_signum: int, _frame: Any) -> None:
            runtime_stop.handle_signal()

        # Uvicorn routes its own signal handler to the same stop while it serves.
        signal.signal(signal.SIGTERM, handle_signal)
        signal.signal(signal.SIGINT, handle_signal)
        startup_lease.release()
        try:
            server.run(sockets=[bound_socket])
        except SystemExit:
            # Uvicorn exits when the lifespan startup fails: record that failure below.
            if server.started:
                raise
        if not server.started:
            raise RuntimeError(
                lifespan_capture.startup_failure_message
                or "ASGI lifespan startup failed without a terminal cause."
            )
        return 0
    except Exception as exc:
        code = (
            exc.code
            if isinstance(exc, (RuntimeEndpointError, SupervisorError, DatabaseOwnedError))
            else "application_runtime_startup_failed"
        )
        cause = _record_startup_error(
            error_path,
            app_name=app_name,
            startup_attempt_id=startup_attempt_id,
            code=code,
            exc=exc,
        )
        if coordinator is not None and supervised_generation is not None:
            try:
                coordinator.publish_failed(
                    supervised_generation,
                    code=code,
                    message=str(exc),
                    cause=cause,
                    # The runtime process itself failed: the failure is final.
                    scope=StartupFailureScope.RUNTIME,
                )
            except RuntimeError:
                pass
        return 1
    finally:
        if stop is not None:
            stop.finish()
        try:
            if runtime is not None:
                runtime.shutdown_cli_scheduler()
            if listeners is not None:
                asyncio.run(listeners.close())
            if bound_socket is not None:
                bound_socket.close()
            unregister_installed_runtime()
            release_installed_runtime()
            if runtime_id is not None:
                _remove_owned_service_info(info_path, runtime_id)
            if owned_databases is not None:
                try:
                    database_path.unlink()
                except FileNotFoundError:
                    pass
            if generation_started and record is not None:
                try:
                    record("stopped")
                except OSError:
                    pass
        finally:
            try:
                # Free the databases before the service lock: a stop that sees the service
                # lock free can then migrate them at once.
                if owned_databases is not None:
                    owned_databases.close()
            finally:
                try:
                    startup_lease.release()
                finally:
                    lock.release()


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["ServiceLock", "main"]
