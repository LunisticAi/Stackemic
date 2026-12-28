from __future__ import annotations

import os
import sys
import types

from stackemic.tooling.commands import run as run_command


class _Args:
    app = "app:app"
    host = "127.0.0.1"
    port = 8000
    reload = False
    processes = 1
    log_level = "info"


def _target() -> tuple[object, object, bool]:
    application = types.SimpleNamespace(
        state=types.SimpleNamespace(stackemic_instance=types.SimpleNamespace(runtime_origin=None))
    )
    return application, application, False


def test_run_server_injects_loopback_discovery_origin(monkeypatch):
    events: dict[str, str] = {}

    def fake_run(app_path, host, port, reload, workers, log_level, factory):
        events["origin"] = os.getenv("STACKEMIC_DEVTOOLS_ORIGIN", "")
        events["app_path"] = app_path
        events["host"] = host
        events["port"] = port
        events["reload"] = reload
        return None

    monkeypatch.setattr(sys, "argv", ["stackemic", "run"])
    fake_uvicorn = types.SimpleNamespace(run=fake_run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.setattr(
        run_command,
        "load_server_target",
        lambda app_path, import_string: _target(),
    )

    args = _Args()
    run_command._run_server(args)

    assert events["origin"] == "http://127.0.0.1:8000"
    assert hasattr(events["app_path"], "state")
    assert events["host"] == "127.0.0.1"
    assert events["port"] == 8000


def test_run_server_clears_non_loopback_discovery_origin(monkeypatch, capsys):
    events: dict[str, str] = {}

    def fake_run(app_path, host, port, reload, workers, log_level, factory):
        events["origin"] = os.getenv("STACKEMIC_DEVTOOLS_ORIGIN", "")
        return None

    monkeypatch.setattr(sys, "argv", ["stackemic", "run"])
    fake_uvicorn = types.SimpleNamespace(run=fake_run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setenv("STACKEMIC_DEVTOOLS_ORIGIN", "http://127.0.0.1:8000")
    monkeypatch.setattr(
        run_command,
        "load_server_target",
        lambda app_path, import_string: _target(),
    )

    args = _Args()
    args.host = "0.0.0.0"
    run_command._run_server(args)

    assert "STACKEMIC_DEVTOOLS_ORIGIN" not in os.environ
    assert events["origin"] == ""
    out = capsys.readouterr().out
    assert "Live DevTools discovery is disabled for non-loopback host." in out


def test_run_server_tells_the_workers_how_many_processes_serve(monkeypatch):
    seen: list[str | None] = []

    def fake_run(app_path, host, port, reload, workers, log_level, factory):
        seen.append(os.environ.get("STACKEMIC_SERVER_PROCESSES"))

    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=fake_run))
    monkeypatch.delenv("STACKEMIC_SERVER_PROCESSES", raising=False)
    monkeypatch.setattr(
        run_command, "load_server_target", lambda app_path, import_string: _target()
    )
    args = _Args()
    args.processes = 3

    run_command._run_server(args)

    assert seen == ["3"]
    assert "STACKEMIC_SERVER_PROCESSES" not in os.environ
