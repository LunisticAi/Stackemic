"""ASGI launchers for embedded apps and installed OS-user runtimes.

Usage
-----
    python -m stackemic.adapters.asgi.launcher myapp --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import os
import shlex
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from stackemic._threads import isolated_thread
from stackemic.runtime.application_service import (
    ApplicationRuntimeAddressInUse,
    ApplicationRuntimeClient,
    ApplicationRuntimeDisabled,
    ApplicationRuntimeError,
    ApplicationRuntimeStaleClient,
    ApplicationRuntimeStartupError,
    ApplicationRuntimeUnreachable,
)
from stackemic.runtime.application_service.app_registry import infer_app_name

_PROGRESS_INTERVAL_SECONDS = 15.0


def resolve_and_serve(
    app_name: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Bind a public socket inside the OS-user application runtime.

    Runtime readiness and the listener lease each finish within the startup
    budget (``STACKEMIC_RUNTIME_STARTUP_TIMEOUT_SECONDS``). While the launcher
    waits, it prints one progress line to stderr every 15 seconds.
    """

    name = app_name or infer_app_name(suffixes=("-serve", "-asgi", "_serve", "_asgi"))
    runtime = ApplicationRuntimeClient(app_name=name)
    try:
        with _reporting_wait(
            "runtime_readiness",
            progress=lambda: _readiness_progress(runtime.startup_progress()),
        ):
            ready = runtime.ensure_running()
    except ApplicationRuntimeStartupError as exc:
        exc.evidence.update(
            {
                "operation": "runtime_readiness",
                "launcher_pid": os.getpid(),
                "runtime_pid": exc.evidence.get("lock_owner_pid"),
            }
        )
        raise
    lease = _lease_listener(runtime, host=host, port=port, ready=ready)
    try:
        _monitor_listener(
            runtime,
            host=host,
            port=port,
            ready=ready,
            lease=lease,
        )
    except KeyboardInterrupt:
        print(
            "\nStopped listening. The application still runs in the background. "
            f"To stop it: {_stackemic_command()} runtime stop {name}",
            file=sys.stderr,
        )
        raise


def _stackemic_command() -> str:
    """The Stackemic CLI beside this interpreter: a project environment is often not on the PATH."""

    program = Path(sys.executable).parent / ("stackemic.exe" if os.name == "nt" else "stackemic")
    if not program.is_file():
        return "stackemic"
    try:
        program = program.relative_to(Path.cwd())
    except ValueError:
        pass
    return shlex.quote(str(program)) if os.name != "nt" else str(program)


def run_asgi(app: Any, host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> int:
    """Serve an ASGI app with uvicorn and return a process-style exit code."""
    _serve(app, host=host, port=port, reload=reload)
    return 0


def _lease_listener(
    runtime: ApplicationRuntimeClient,
    *,
    host: str,
    port: int,
    ready: Mapping[str, Any],
) -> dict[str, Any]:
    budget = float(runtime.startup_timeout_seconds)
    runtime_pid = ready.get("pid")
    started = time.monotonic()
    try:
        with _reporting_wait(
            f"listener_lease of {host}:{port}",
            progress=lambda: f"; runtime pid {runtime_pid}",
        ):
            return runtime.acquire_asgi_listener(host, port, timeout_seconds=budget)
    except ApplicationRuntimeUnreachable as exc:
        raise ApplicationRuntimeStartupError(
            "application_runtime_listener_lease_timeout",
            f"Runtime pid {runtime_pid} did not grant the {host}:{port} listener lease "
            f"within the {budget:g} s startup budget: {exc}",
            status="active_unreachable",
            evidence={
                "operation": "listener_lease",
                "host": host,
                "port": port,
                "launcher_pid": os.getpid(),
                "runtime_pid": runtime_pid,
                "runtime_id": ready.get("runtime_id"),
                "elapsed_seconds": round(time.monotonic() - started, 3),
            },
        ) from exc


def _readiness_progress(progress: Mapping[str, Any]) -> str:
    phase = progress.get("phase") or "observing"
    details = f" (phase={phase}); runtime pid {progress.get('runtime_pid') or 'unknown'}"
    if progress.get("runtime_busy"):
        details += "; runtime busy (event loop stalled)"
    return details


@contextmanager
def _reporting_wait(operation: str, *, progress: Callable[[], str]) -> Iterator[None]:
    """Print one stderr line per interval while a blocking runtime call waits."""

    started = time.monotonic()
    stop = threading.Event()

    def report() -> None:
        while not stop.wait(_PROGRESS_INTERVAL_SECONDS):
            print(
                f"Waiting for {operation}{progress()}; {time.monotonic() - started:.0f} s elapsed.",
                file=sys.stderr,
                flush=True,
            )

    thread = isolated_thread(report, name="stackemic-launcher-progress")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def _failure_line(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if not code:
        return f"Error: {exc}"
    evidence = getattr(exc, "evidence", None) or {}
    details = " ".join(
        f"{key}={evidence[key]}"
        for key in ("operation", "launcher_pid", "runtime_pid", "elapsed_seconds")
        if evidence.get(key) is not None
    )
    return f"Error: {exc} (code={code}{' ' + details if details else ''})"


def _monitor_listener(
    runtime: ApplicationRuntimeClient,
    *,
    host: str,
    port: int,
    ready: dict[str, Any],
    lease: dict[str, Any],
    poll_interval_seconds: float = 1.0,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """Keep one public socket leased, restoring only the same compatible generation.

    Each heartbeat waits at most a third of the lease. A busy runtime keeps the
    lease until it expires; a lost lease or a replaced runtime is restored by
    acquiring the socket again. While the app is disabled, the monitor prints the
    reason once and waits until the app runs again. Two cases can never be restored, so they raise an
    ``ApplicationRuntimeStartupError`` and the launcher exits with code 1: a newer
    incompatible generation runs, or this launcher is a stale client that cannot
    start the installed app (``ApplicationRuntimeStaleClient``).
    """

    stop = should_stop or (lambda: False)
    current_runtime_id = str(ready.get("runtime_id") or "")
    current_lease = dict(lease)
    lease_timeout = _lease_timeout(current_lease, poll_interval_seconds)
    renewed_at = time.monotonic()
    disabled_reported = False
    try:
        while not stop():
            request_timeout = max(lease_timeout / 3.0, 0.1)
            lease_id = str(current_lease.get("lease_id") or "")
            if lease_id:
                try:
                    current_lease = runtime.heartbeat_asgi_listener(
                        lease_id,
                        timeout_seconds=request_timeout,
                    )
                except ApplicationRuntimeUnreachable:
                    if time.monotonic() - renewed_at < lease_timeout and _same_runtime_or_busy(
                        runtime, current_runtime_id, request_timeout
                    ):
                        time.sleep(min(poll_interval_seconds, request_timeout))
                        continue
                    current_lease = {}
                except ApplicationRuntimeError:
                    current_lease = {}
                else:
                    renewed_at = time.monotonic()
                    lease_timeout = _lease_timeout(current_lease, poll_interval_seconds)

            if not current_lease:
                try:
                    observed = runtime.probe_readiness(timeout_seconds=request_timeout)
                    if observed is None:
                        observed = runtime.ensure_running()
                except ApplicationRuntimeStaleClient:
                    # The installed app changed after this launcher started: it can never
                    # start the runtime again, so its supervisor must start a current one.
                    raise
                except ApplicationRuntimeDisabled as exc:
                    if not disabled_reported:
                        print(exc, file=sys.stderr, flush=True)
                        disabled_reported = True
                    time.sleep(poll_interval_seconds)
                    continue
                except ApplicationRuntimeError:
                    time.sleep(poll_interval_seconds)
                    continue
                disabled_reported = False
                if observed.get("runtime_fingerprint") != runtime.runtime_fingerprint:
                    raise ApplicationRuntimeStartupError(
                        "application_runtime_generation_changed",
                        "The application runtime now runs a different generation; "
                        f"restart the launcher to serve {host}:{port} again.",
                        status="generation_changed",
                        evidence={
                            "operation": "listener_monitor",
                            "launcher_pid": os.getpid(),
                            "runtime_pid": observed.get("pid"),
                        },
                    )
                observed_runtime_id = str(observed.get("runtime_id") or "")
                if not observed_runtime_id or observed.get("status") != "ready":
                    time.sleep(poll_interval_seconds)
                    continue
                try:
                    current_lease = runtime.acquire_asgi_listener(
                        host,
                        port,
                        timeout_seconds=lease_timeout,
                    )
                except ApplicationRuntimeError:
                    time.sleep(poll_interval_seconds)
                    continue
                current_runtime_id = observed_runtime_id
                renewed_at = time.monotonic()
                lease_timeout = _lease_timeout(current_lease, poll_interval_seconds)

            time.sleep(min(poll_interval_seconds, max(lease_timeout / 3.0, 0.1)))
    finally:
        lease_id = str(current_lease.get("lease_id") or "")
        if lease_id:
            try:
                runtime.release_asgi_listener(
                    lease_id,
                    timeout_seconds=max(lease_timeout / 3.0, 0.1),
                )
            except ApplicationRuntimeError:
                pass


def _lease_timeout(lease: dict[str, Any], poll_interval_seconds: float) -> float:
    return float(lease.get("lease_timeout_seconds") or poll_interval_seconds * 3)


def _same_runtime_or_busy(
    runtime: ApplicationRuntimeClient,
    runtime_id: str,
    timeout_seconds: float,
) -> bool:
    """Tell a busy runtime, which still holds the lease, from a stopped or replaced one."""

    try:
        observed = runtime.probe_readiness(timeout_seconds=timeout_seconds)
    except ApplicationRuntimeError:
        return True
    return observed is not None and str(observed.get("runtime_id") or "") == runtime_id


def _serve(app: Any, host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Serve an ASGI app with uvicorn if available."""
    try:
        import uvicorn
    except ImportError:
        raise RuntimeError(
            "uvicorn is required to serve ASGI apps. "
            "Install it with: pip install stackemic[starlette]"
        )
    uvicorn.run(app, host=host, port=port, reload=reload)


_USAGE = """Usage: <application>-serve [--app NAME] [--host HOST] [--port PORT]

Serve an installed Stackemic application over HTTP.

  --app NAME   the installed application (default: from the command name)
  --host HOST  the address to listen on (default: 127.0.0.1)
  --port PORT  the port to listen on (default: 8000)
  -h, --help   show this message

The application keeps running in the background after this command ends.
Stop it with: stackemic runtime stop NAME"""


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the ASGI launcher.

    Parameters
    ----------
    argv : list of str, optional
        Command-line arguments. If None, sys.argv[1:] is used.

    Returns
    -------
    int
        Exit code (0 on success, 1 on error).
    """
    if argv is None:
        argv = sys.argv[1:]
    if "--help" in argv or "-h" in argv:
        print(_USAGE)
        return 0

    app_name: str | None = None
    host = "127.0.0.1"
    port = 8000
    args_iter = iter(argv)
    for arg in args_iter:
        if arg == "--app":
            try:
                app_name = next(args_iter)
            except StopIteration:
                print("--app requires a value", file=sys.stderr)
                return 1
        elif arg == "--host":
            try:
                host = next(args_iter)
            except StopIteration:
                print("--host requires a value", file=sys.stderr)
                return 1
        elif arg == "--port":
            try:
                port = int(next(args_iter))
            except (StopIteration, ValueError):
                print("--port requires an integer value", file=sys.stderr)
                return 1
        else:
            if arg.startswith("-") or app_name is not None:
                print(f"Unknown argument: {arg}", file=sys.stderr)
                return 1
            app_name = arg

    try:
        if app_name is None:
            app_name = infer_app_name(suffixes=("-serve", "-asgi", "_serve", "_asgi"))
        resolve_and_serve(app_name, host=host, port=port)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError) as e:
        print(_failure_line(e), file=sys.stderr)
        if isinstance(e, ApplicationRuntimeAddressInUse):
            print("Use another port with --port, for example --port 8001.", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
