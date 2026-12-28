"""The startup report: its facts, its two forms, and which starts announce it."""

from __future__ import annotations

import io
import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, POST, BaseModel, JobsConfig, Stack, Stackemic
from stackemic.adapters.sdk import application_lifespan_for
from stackemic.databases import SQLite
from stackemic.runtime.serve import startup_report
from stackemic.runtime.serve.startup_report import render_startup_report, startup_facts
from starlette.testclient import TestClient


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class Ping(Stack(BaseModel)):
    @GET("/ping", auth=False)
    def ping(self) -> dict[str, bool]:
        return {"ok": True}

    @POST("/pong", auth=False)
    def pong(self) -> dict[str, bool]:
        return {"ok": True}


def _application(tmp_path: Path, name: str = "report-app", **options: Any) -> Stackemic:
    options.setdefault("mode", "dev")
    options.setdefault("stacks", [Ping])
    return Stackemic(
        name,
        database=SQLite(str(tmp_path / f"{name}.sqlite3")),
        project_root=tmp_path,
        prefix="/api",
        **options,
    )


def _facts(**changes: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "application": "shop",
        "mode": "dev",
        "ready_seconds": 1.84,
        "python": {
            "version": "3.14.10",
            "free_threaded": True,
            "gil_enabled": False,
            "cpu_count": 32,
        },
        "http": {
            "adapter": "starlette",
            "routes": 42,
            "prefix": "/api",
            "url": "http://127.0.0.1:8000/api",
        },
        "mcp": [{"server": "default", "endpoints": 12, "paths": ["/mcp/default"]}],
        "applications": [],
        "database": {"backend": "sqlite", "in_memory": False, "journal_mode": "wal"},
        "schema": {"management": "bootstrap", "model_differences": 0},
        "jobs": True,
        "auth": {"configured": False, "public_routes": 42, "closed_by_root": 0},
        "limits": {"sync_workers": 64, "request_timeout_seconds": 30.0},
        "notices": [],
    }
    facts.update(changes)
    return facts


@pytest.fixture(autouse=True)
def _no_server_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    """``stackemic run`` sets the origin in its process, also when another test runs it."""

    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> _Terminal:
    stream = _Terminal()
    monkeypatch.setattr(startup_report, "_stderr", lambda: stream)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    return stream


@pytest.fixture
def pipe(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    stream = io.StringIO()
    monkeypatch.setattr(startup_report, "_stderr", lambda: stream)
    return stream


@pytest.fixture
def unconfigured_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(startup_report._LOGGER, "hasHandlers", lambda: False)


def test_the_terminal_report_lists_the_characteristics() -> None:
    assert render_startup_report(_facts(), color=False) == (
        "shop · dev · ready in 1.8 s\n"
        "  Python     3.14.10t, GIL off, 32 cores\n"
        "  HTTP       Starlette, 42 routes, http://127.0.0.1:8000/api\n"
        "  MCP        1 server, 12 endpoints, /mcp/default\n"
        "  Database   SQLite (WAL), schema up to date\n"
        "  Jobs       on\n"
        "  Limits     64 sync workers, 30 s request timeout\n"
        "  Auth       off, 42 of 42 routes public\n"
    )


def test_the_terminal_report_covers_the_other_shapes() -> None:
    report = render_startup_report(
        _facts(
            python={
                "version": "3.12.4",
                "free_threaded": False,
                "gil_enabled": True,
                "cpu_count": 1,
            },
            http={"adapter": "fastapi", "routes": 1, "prefix": "", "url": None},
            mcp=[
                {
                    "server": str(number),
                    "endpoints": 1,
                    "paths": [f"/mcp/{number}", f"/mcp/{number}/sse"],
                }
                for number in range(5)
            ],
            applications=[{"name": "billing", "mount_path": "/apps/billing"}],
            database={"backend": "sqlite", "in_memory": True, "journal_mode": "wal"},
            jobs=False,
            auth={"configured": True, "public_routes": 0, "closed_by_root": 0},
            notices=[{"code": "example", "message": "Read this."}],
        ),
        color=False,
    )
    assert "  Python     3.12.4, GIL on, 1 core\n" in report
    assert "  HTTP       FastAPI, 1 route, /\n" in report
    assert "  MCP        5 servers, 5 endpoints, /mcp/0, /mcp/1, /mcp/2, +2 more\n" in report
    assert "  Apps       billing (/apps/billing)\n" in report
    assert "  Database   SQLite (in memory)\n" in report
    assert "  Jobs       off\n" in report
    assert "  Auth       on, no public routes\n" in report
    assert report.endswith("  ! Read this.\n")


def test_the_terminal_report_lists_the_worker_pools() -> None:
    workers = {
        "running": True,
        "pools": [{"name": "graph", "processes": 4, "endpoints": 12}],
        "main_only": ["Note.watch"],
        "streams": ["graph"],
    }

    report = render_startup_report(_facts(workers=workers), color=False)

    assert "  Workers    graph (4 processes, 12 endpoints)\n" in report
    assert [item["code"] for item in startup_report._notices(_facts(workers=workers))] == [
        "worker_routes_in_main_process",
        "worker_pool_streams",
    ]


def test_pools_that_do_not_run_have_no_row_and_are_notices() -> None:
    workers = {"running": False, "pools": [], "main_only": ["Note.watch"], "streams": []}
    facts = _facts(workers=workers)

    assert "Workers" not in render_startup_report(facts, color=False)
    assert [item["code"] for item in startup_report._notices(facts)] == [
        "worker_pools_off_in_memory",
        "worker_routes_in_main_process",
    ]


def test_a_process_of_unknown_age_is_ready() -> None:
    report = render_startup_report(_facts(ready_seconds=None), color=False)
    assert report.startswith("shop · dev · ready\n")


def test_an_application_without_mcp_has_no_mcp_row() -> None:
    assert "MCP" not in render_startup_report(_facts(mcp=[]), color=False)


def test_the_facts_describe_the_started_application(tmp_path: Path) -> None:
    api = _application(tmp_path, jobs=JobsConfig(), sync_worker_limit=7)
    assert startup_facts(api) is None

    with TestClient(api.app):
        facts = startup_facts(api)

    assert facts is not None
    assert facts["application"] == "report-app"
    assert facts["mode"] == "dev"
    assert facts["ready_seconds"] > 0
    assert facts["python"]["version"] == ".".join(map(str, sys.version_info[:3]))
    assert facts["http"] == {"adapter": "starlette", "routes": 2, "prefix": "/api", "url": None}
    assert facts["mcp"] == []
    assert facts["database"] == {"backend": "sqlite", "in_memory": False, "journal_mode": "delete"}
    assert facts["schema"] == {"management": "bootstrap", "model_differences": 0}
    assert facts["jobs"] is True
    assert facts["auth"] == {"configured": False, "public_routes": 2, "closed_by_root": 0}
    assert facts["limits"] == {"sync_workers": 7, "request_timeout_seconds": 30.0}
    assert facts["notices"] == []
    assert str(tmp_path) not in json.dumps(facts)


def test_the_url_comes_from_the_runtime_origin(tmp_path: Path) -> None:
    api = _application(tmp_path, runtime_origin="http://127.0.0.1:8123")
    with TestClient(api.app):
        facts = startup_facts(api)
    assert facts is not None
    assert facts["http"]["url"] == "http://127.0.0.1:8123/api"


@pytest.mark.parametrize(
    ("build", "enabled", "flag", "noticed"),
    [(1, True, None, True), (1, False, None, False), (1, True, 1, False), (0, True, 1, False)],
    ids=["an-import-enabled-it", "off", "the-operator-enabled-it", "gil-build"],
)
def test_a_gil_that_an_import_enabled_is_a_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: int,
    enabled: bool,
    flag: int | None,
    noticed: bool,
) -> None:
    api = _application(tmp_path)
    with TestClient(api.app):
        monkeypatch.setattr(startup_report, "_FREE_THREADED_BUILD", bool(build))
        monkeypatch.setattr(startup_report, "_gil_enabled", lambda: enabled)
        monkeypatch.setattr(startup_report, "_gil_flag", lambda: flag)
        facts = startup_facts(api)
    assert facts is not None
    codes = [notice["code"] for notice in facts["notices"]]
    assert codes == (["gil_enabled_by_import"] if noticed else [])


def _codes(facts: dict[str, Any] | None) -> list[str]:
    assert facts is not None
    return [notice["code"] for notice in facts["notices"]]


class Mixed(Stack(BaseModel)):
    @GET("/open", auth=False)
    def open(self) -> dict[str, bool]:
        return {"ok": True}

    @GET("/closed")
    def closed(self) -> dict[str, bool]:
        return {"ok": True}


def test_closed_routes_without_auth_are_a_notice(tmp_path: Path) -> None:
    api = _application(tmp_path, stacks=[Mixed])
    with TestClient(api.app) as client:
        facts = startup_facts(api)
        statuses = {path: client.get(path).status_code for path in _paths(api)}
    assert facts is not None
    assert facts["auth"] == {"configured": False, "public_routes": 1, "closed_by_root": 0}
    assert _codes(facts) == ["closed_routes_without_auth"]
    assert facts["notices"][0]["message"].startswith("1 route refuses anonymous calls")
    # The report counts what the server does.
    assert sorted(statuses.values()) == [200, 403]


def _paths(api: Stackemic) -> list[str]:
    return [route.path for route in api.config.iter_routes()]


def test_an_auth_policy_configures_auth(tmp_path: Path) -> None:
    api = _application(tmp_path, stacks=[Mixed], auth_policy=lambda *_args: None)
    with TestClient(api.app):
        facts = startup_facts(api)
    assert facts is not None
    assert facts["auth"] == {"configured": True, "public_routes": 1, "closed_by_root": 0}
    assert _codes(facts) == []


def test_a_policy_default_can_open_the_routes(tmp_path: Path) -> None:
    api = _application(tmp_path, stacks=[Mixed], policy_defaults={"auth": {"enabled": False}})
    with TestClient(api.app):
        facts = startup_facts(api)
    assert facts is not None
    assert facts["auth"] == {"configured": False, "public_routes": 2, "closed_by_root": 0}
    assert _codes(facts) == []


def test_models_that_differ_from_the_revisions_are_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "stackemic.runtime.services.schema_management.policy.model_differences",
        lambda *_args: ["one", "two", "three"],
    )
    api = _application(tmp_path)
    with TestClient(api.app):
        facts = startup_facts(api)
    assert facts is not None
    assert facts["schema"]["model_differences"] == 3
    assert _codes(facts) == ["models_differ_from_revisions"]
    assert "3 changes" in facts["notices"][0]["message"]
    assert "models differ from the revisions" in render_startup_report(facts, color=False)


def test_a_dev_terminal_gets_the_report_in_color(tmp_path: Path, terminal: _Terminal) -> None:
    with TestClient(_application(tmp_path).app):
        pass
    report = terminal.getvalue()
    assert report.startswith("\x1b[1mreport-app\x1b[0m · dev · ready in ")
    assert report.count("ready in") == 1


@pytest.mark.parametrize(("name", "value"), [("NO_COLOR", "1"), ("TERM", "dumb")])
def test_a_terminal_without_color_gets_plain_text(
    tmp_path: Path,
    terminal: _Terminal,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv(name, value)
    with TestClient(_application(tmp_path).app):
        pass
    assert terminal.getvalue().startswith("report-app · dev · ready in ")
    assert "\x1b" not in terminal.getvalue()


@pytest.mark.usefixtures("unconfigured_logging")
def test_a_pipe_gets_one_json_line(tmp_path: Path, pipe: io.StringIO) -> None:
    with TestClient(_application(tmp_path).app):
        pass
    (line,) = pipe.getvalue().splitlines()
    record = json.loads(line)
    assert record["event"] == "stackemic.startup_report"
    assert record["level"] == "info"
    assert record["application"] == "report-app"
    assert record["http"]["routes"] == 2


def test_configured_logging_gets_one_record(
    tmp_path: Path, pipe: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="stackemic.runtime.startup")
    with TestClient(_application(tmp_path).app):
        pass
    (record,) = [item for item in caplog.records if item.name == "stackemic.runtime.startup"]
    assert record.levelno == logging.INFO
    assert record.event == "stackemic.startup_report"  # type: ignore[attr-defined]
    assert record.startup_report["application"] == "report-app"  # type: ignore[attr-defined]
    assert "HTTP Starlette, 2 routes, /api" in record.getMessage()
    assert "\n" not in record.getMessage()
    assert pipe.getvalue() == ""


def test_a_notice_raises_the_log_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(startup_report, "_FREE_THREADED_BUILD", True)
    monkeypatch.setattr(startup_report, "_gil_enabled", lambda: True)
    monkeypatch.setattr(startup_report, "_gil_flag", lambda: None)
    with TestClient(_application(tmp_path).app):
        pass
    (record,) = [item for item in caplog.records if item.name == "stackemic.runtime.startup"]
    assert record.levelno == logging.WARNING


@pytest.mark.usefixtures("unconfigured_logging")
def test_off_announces_nothing_and_keeps_the_facts(tmp_path: Path, terminal: _Terminal) -> None:
    api = _application(tmp_path, startup_report="off")
    with TestClient(api.app):
        assert startup_facts(api) is not None
    assert terminal.getvalue() == ""


@pytest.mark.usefixtures("unconfigured_logging")
async def test_a_lease_announces_nothing(tmp_path: Path, terminal: _Terminal) -> None:
    """A CLI command, an MCP stdio server, and an in-process host lease the application."""

    api = _application(tmp_path)
    coordinator = application_lifespan_for(api)
    assert coordinator is not None
    async with coordinator.lease():
        assert api.runtime_state.status == "ready"
    assert terminal.getvalue() == ""


@pytest.mark.usefixtures("unconfigured_logging")
def test_only_the_root_announces_a_preserved_application(
    tmp_path: Path, terminal: _Terminal
) -> None:
    class Bill(Stack(BaseModel)):
        @GET("/bill", auth=False)
        def bill(self) -> dict[str, bool]:
            return {"ok": True}

    child = _application(tmp_path, "billing", stacks=[Bill])
    root = _application(tmp_path, apps=[child], apps_modes={"billing": "preserve"})
    with TestClient(root.app):
        pass
    report = terminal.getvalue()
    assert report.count("ready in") == 1
    assert "billing (/apps/billing)" in report


@pytest.mark.usefixtures("unconfigured_logging")
def test_a_start_that_fails_after_the_core_announces_nothing(
    tmp_path: Path, terminal: _Terminal
) -> None:
    class Bill(Stack(BaseModel)):
        @GET("/bill", auth=False)
        def bill(self) -> dict[str, bool]:
            return {"ok": True}

    child = _application(tmp_path, "billing", stacks=[Bill])

    @child.on_start
    def refuse(_event: object) -> None:
        raise RuntimeError("the child refuses to start")

    root = _application(tmp_path, apps=[child], apps_modes={"billing": "preserve"})
    with pytest.raises(RuntimeError, match="the child refuses to start"):
        with TestClient(root.app):
            pass
    assert "ready in" not in terminal.getvalue()


def test_a_report_that_fails_does_not_stop_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*_args: object) -> None:
        raise OSError("the terminal is gone")

    monkeypatch.setattr(startup_report, "_emit", fail)
    with TestClient(_application(tmp_path).app) as client:
        assert client.get("/api/ping").status_code in {200, 404}
    assert "startup report" in caplog.text


@pytest.mark.parametrize("value", ["on", "", None, True])
def test_the_option_accepts_auto_and_off_only(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match="startup_report must be one of: auto, off"):
        _application(tmp_path, startup_report=value)


class Note(Stack(BaseModel)):
    title: str

    @GET
    def read(self) -> dict[str, bool]:
        return {"ok": True}

    @GET(auth=False)
    def ping(self) -> dict[str, bool]:
        return {"ok": True}


@pytest.mark.parametrize(
    ("options", "opened"),
    [
        ({}, []),
        ({"access": "public"}, ["Note.read"]),
        ({"access": "public", "transports": ("in-process", "stdio")}, []),
        ({"access": "public", "endpoints": ["Note.ping"]}, []),
    ],
)
def test_the_report_names_closed_routes_that_a_public_mcp_server_opens(
    tmp_path: Path, options: dict[str, Any], opened: list[str]
) -> None:
    pytest.importorskip("stackemic.adapters.fastmcp")
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter

    application = _application(
        tmp_path, stacks=[Note], adapters=[StarletteAdapter(), FastMCPAdapter()]
    )
    application.fastmcp.server(**options)
    with TestClient(application.app):
        facts = startup_facts(application)

    assert facts is not None
    [server] = facts["mcp"]
    assert server["opened"] == opened
    messages = [
        notice["message"] for notice in facts["notices"] if notice["code"] == "mcp_opens_routes"
    ]
    assert len(messages) == bool(opened)
    if opened:
        assert "Note.read" in messages[0]
        assert "Note.ping" not in messages[0]


@pytest.mark.parametrize(
    ("processes", "options", "needs_one"),
    [
        ("2", {}, True),
        ("1", {}, False),
        (None, {}, False),
        ("2", {"http_app_options": {"stateless_http": True}}, False),
        ("2", {"transports": ("in-process", "stdio")}, False),
    ],
)
def test_several_processes_name_each_mcp_server_that_needs_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processes: str | None,
    options: dict[str, Any],
    needs_one: bool,
) -> None:
    pytest.importorskip("stackemic.adapters.fastmcp")
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter

    if processes is None:
        monkeypatch.delenv("STACKEMIC_SERVER_PROCESSES", raising=False)
    else:
        monkeypatch.setenv("STACKEMIC_SERVER_PROCESSES", processes)
    application = _application(tmp_path, adapters=[StarletteAdapter(), FastMCPAdapter()])
    options.setdefault("tool_content", {"decomposition": "never"})
    application.fastmcp.server("support", **options)
    with TestClient(application.app):
        facts = startup_facts(application)

    assert facts is not None
    messages = [
        notice["message"]
        for notice in facts["notices"]
        if notice["code"] == "mcp_needs_one_process"
    ]
    assert len(messages) == needs_one
    if needs_one:
        assert "support" in messages[0]
        assert "stateless_http" in messages[0] and "decomposition" in messages[0]
