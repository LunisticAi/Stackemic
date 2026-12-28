"""The rules of ``workers.py``."""

from __future__ import annotations

import importlib
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service import file_exports
from stackemic.runtime.application_service.file_exports import load_application_export
from stackemic.runtime.workers import source as source_module
from stackemic.runtime.workers.source import load_worker_pools

APP = textwrap.dedent(
    """
    from stackemic import GET, POST, WEBSOCKET, BaseModel, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column


    class CodeGraph(Stack(BaseModel)):
        __tablename__ = "worker_graphs"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET("context")
        def context(self) -> dict:
            return {}

        @POST("impact")
        def impact(self) -> dict:
            return {}

        @WEBSOCKET("live")
        async def live(self, websocket) -> None:
            return None


    class Notes(Stack(BaseModel)):
        __tablename__ = "worker_notes"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET("count")
        def count(self) -> int:
            return 0


    api = Stackemic(
        "graphs",
        stacks=[CodeGraph, Notes],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    """
)


def _workers(*pools: str, header: str = "from app import api") -> str:
    return header + "\n" + "\n".join(f"api.workers.pool({pool})" for pool in pools) + "\n"


@pytest.fixture
def load_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    previous = sys.modules.pop("app", None)
    monkeypatch.syspath_prepend(str(tmp_path))

    def _load(workers: str | None = None, app_source: str = APP) -> Any:
        (tmp_path / "app.py").write_text(app_source, encoding="utf-8")
        if workers is not None:
            (tmp_path / "workers.py").write_text(workers, encoding="utf-8")
        sys.modules.pop("app", None)
        importlib.invalidate_caches()
        return importlib.import_module("app").api

    yield _load
    sys.modules.pop("app", None)
    if previous is not None:
        sys.modules["app"] = previous


def _ids(api: Any, *names: str) -> set[str]:
    return {route.id for route in api.config.iter_routes() if route.method_name in names}


def test_a_missing_file_declares_no_pool(load_app) -> None:
    api = load_app()

    assert load_worker_pools(api) is None
    assert api.workers.declared == ()


def test_pools_name_the_routes_that_run_in_workers(load_app) -> None:
    api = load_app(
        _workers(
            "'graph', endpoints=['CodeGraph.context', 'CodeGraph.impact'], processes=4",
            "'notes', endpoints='Notes.*', processes=1, queue_limit=0",
        )
    )

    resolved = load_worker_pools(api)

    assert dict(resolved.by_route) == {
        **{route: "graph" for route in _ids(api, "context", "impact")},
        **{route: "notes" for route in _ids(api, "count")},
    }
    assert resolved.main_only == ()


@pytest.mark.parametrize(
    ("options", "processes", "filled"),
    [("", 4, True), (', resilience={"max_concurrency": 2}', 2, True)]
    + [(', resilience={"max_concurrency": 2}', 3, False)],
)
def test_the_description_names_pools_that_streams_can_fill(
    load_app, options: str, processes: int, filled: bool
) -> None:
    source = APP.replace('@GET("count")', f'@STREAM\n    @GET("count"{options})').replace(
        "import GET,", "import GET, STREAM,"
    )
    api = load_app(
        _workers(
            f"'notes', endpoints='Notes.*', processes={processes}",
            "'graph', endpoints='CodeGraph.context', processes=1",
        ),
        source,
    )

    load_worker_pools(api)

    assert api.workers.describe()["streams"] == (["notes"] if filled else [])


def test_an_expansion_leaves_main_only_routes_in_the_main_process(load_app) -> None:
    api = load_app(_workers("'all', endpoints='*', processes=1"))

    resolved = load_worker_pools(api)

    assert set(resolved.by_route) == _ids(api, "context", "impact", "count")
    assert {item.route_id for item in resolved.main_only} == _ids(api, "live")


@pytest.mark.parametrize("attribute", ["watchers", "watcher_autostart", "network_autostart"])
def test_an_exact_selector_of_a_main_only_route_fails(load_app, attribute: str) -> None:
    api = load_app(_workers("'graph', endpoints='CodeGraph.context', processes=1"))
    (route,) = [r for r in api.config.iter_routes() if r.method_name == "context"]
    if attribute == "watchers":
        route.watchers = {"default": "config.json"}
    else:
        route.options.autostart = (
            ("watchers",) if attribute == "watcher_autostart" else ("network",)
        )

    with pytest.raises(ValueError, match="only in the main process"):
        load_worker_pools(api)


@pytest.mark.parametrize(
    ("pools", "message"),
    [
        (["'graph', endpoints='CodeGraph.live', processes=1"], "WebSocket"),
        (
            [
                "'one', endpoints='CodeGraph.context', processes=1",
                "'two', endpoints='CodeGraph.*', processes=1",
            ],
            "is in worker pool",
        ),
        (["'graph', endpoints='CodeGraph.missing', processes=1"], "missing"),
        (["'graph', endpoints=[], processes=1"], "selects no endpoint"),
        (
            [
                "'graph', endpoints='Notes.*', processes=1",
                "'graph', endpoints='CodeGraph.*', processes=1",
            ],
            "declared twice",
        ),
        (["'graph', endpoints='*', processes=0"], "processes"),
        (["'graph', endpoints='*', processes=1, queue_limit=-1"], "queue_limit"),
        ([], "declares no pool"),
        (
            ["'graph', endpoints={'Notes.count': {'description': 'x'}}, processes=1"],
            "accepts no options",
        ),
    ],
)
def test_a_wrong_declaration_fails(load_app, pools: list[str], message: str) -> None:
    api = load_app(_workers(*pools))

    with pytest.raises(ValueError, match=message):
        load_worker_pools(api)


def test_a_pool_call_outside_workers_py_fails(load_app) -> None:
    source = APP + "api.workers.pool('graph', endpoints='*', processes=1)\n"

    with pytest.raises(RuntimeError, match="Declare pools in workers.py next to app.py."):
        load_app(app_source=source)


def test_a_symbolic_link_is_refused(load_app, tmp_path: Path) -> None:
    api = load_app()
    (tmp_path / "other.py").write_text(_workers("'a', endpoints='*', processes=1"))
    (tmp_path / "workers.py").symlink_to(tmp_path / "other.py")

    with pytest.raises(ValueError, match="regular file"):
        load_worker_pools(api)


def test_a_flat_installed_application_loads_a_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Distribution:
        metadata = {"Name": "graphs"}
        version = "1.0.0"
        _path = tmp_path / "graphs-1.0.dist-info"

        def locate_file(self, relative: object) -> Path:
            return tmp_path / str(relative)

        def read_text(self, _filename: str) -> None:
            return None

    distribution = Distribution()
    payload = (
        tmp_path
        / file_exports.PAYLOAD_DIRECTORY
        / file_exports.application_payload_key("graphs", "graphs")
    )
    payload.mkdir(parents=True)
    # Another file maps another model, so it cannot take the tables of the "app" module.
    installed = APP.replace('"worker_', '"installed_worker_')
    (payload / "app.py").write_text(installed, encoding="utf-8")
    (payload / "pool_sizes.py").write_text("GRAPH = 3\n", encoding="utf-8")
    (payload / "workers.py").write_text(
        _workers(
            "'graph', endpoints='CodeGraph.*', processes=GRAPH",
            header="from app import api\nfrom pool_sizes import GRAPH",
        ),
        encoding="utf-8",
    )
    entry_point = SimpleNamespace(
        name="graphs", value=file_exports.APPLICATION_EXPORT_VALUE, dist=distribution
    )
    monkeypatch.setattr(source_module, "find_app_entry_point", lambda _name: entry_point)
    api = load_application_export(entry_point)

    for _ in range(2):
        load_worker_pools(api)
        assert [pool.processes for pool in api.workers.declared] == [3]
