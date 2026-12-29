from __future__ import annotations

import argparse
import os
import shutil
import weakref
from pathlib import Path

import pytest
from sqlalchemy import Engine, event
from stackemic.core.models import orm as model_orm
from stackemic.runtime.application_service.paths import ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY

from packages.stackemic.tests.artifact_guard import default_cache_dir
from tools.test_lanes import lane_for_test_path
from tools.test_parts import files_of_part, parse_part
from tools.test_runtime_isolation import (
    RootRelease,
    RuntimeIsolationSession,
    default_sessions_base,
    reap_abandoned_sessions,
    stop_isolated_runtimes,
)

# Typer writes color codes on GitHub Actions also when the output is not a terminal, and the
# tests read plain text. Typer reads this when it is imported.
os.environ.setdefault("_TYPER_FORCE_DISABLE_TERMINAL", "1")

# The generated cache is keyed by application name, so two pytest processes on one checkout
# would read each other's half-written artifacts, and the user cache would collect the names of
# test applications. Each process gets its own folder, removed when the session ends. An explicit
# STACKEMIC_CACHE_DIR is kept as it is.
_PROCESS_CACHE_DIR = default_cache_dir(Path(__file__).parent) / f"process-{os.getpid()}"
_OWNS_CACHE_DIR = "STACKEMIC_CACHE_DIR" not in os.environ
if _OWNS_CACHE_DIR:
    _PROCESS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["STACKEMIC_CACHE_DIR"] = str(_PROCESS_CACHE_DIR)

_RUNTIME_SESSION = RuntimeIsolationSession(default_sessions_base())


_RUNTIME_ROOT = pytest.StashKey[Path]()


def pytest_sessionstart(session: pytest.Session) -> None:
    """Own this session's runtime roots and stop runtimes left by killed sessions."""

    _RUNTIME_SESSION.open()
    _report(
        session,
        "an abandoned pytest session",
        reap_abandoned_sessions(_RUNTIME_SESSION.base, own=_RUNTIME_SESSION.id),
    )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    del exitstatus
    if _OWNS_CACHE_DIR:
        shutil.rmtree(_PROCESS_CACHE_DIR, ignore_errors=True)
    _report(session, "this pytest session", _RUNTIME_SESSION.close())


def _report(session: pytest.Session, owner: str, release: RootRelease) -> None:
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return
    if release.stopped:
        reporter.write_line(
            f"Stopped application runtimes left by {owner}: {', '.join(release.stopped)}"
        )
    for failure in release.failures:
        reporter.write_line(f"Could not stop an application runtime left by {owner}: {failure}")


def _part(value: str) -> tuple[int, int]:
    try:
        return parse_part(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--part",
        type=_part,
        metavar="N/COUNT",
        help="run one part of the suite, such as 2/6; all parts together are the complete suite",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    part = config.getoption("--part")
    if part is not None:
        files = files_of_part((item.path for item in items), *part)
        config.hook.pytest_deselected(items=[item for item in items if item.path not in files])
        items[:] = [item for item in items if item.path in files]
    for item in items:
        lane = lane_for_test_path(item.path)
        for node in item.listchain():
            node.own_markers[:] = [
                marker
                for marker in node.own_markers
                if marker.name not in {"integration", "e2e", "benchmark"}
            ]
        if lane != "unit":
            item.add_marker(getattr(pytest.mark, lane))


@pytest.fixture(autouse=True)
def _isolated_files_root(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """No test writes into the real user folders: file locations resolve below a temp root."""

    monkeypatch.setenv("STACKEMIC_FILES_ROOT", str(tmp_path_factory.mktemp("files")))


@pytest.fixture(autouse=True)
def _isolated_runtime_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
):
    """No test registers a live runtime in the real per-user runtime registry."""

    monkeypatch.setenv("STACKEMIC_RUNTIME_REGISTRY_DIR", str(tmp_path_factory.mktemp("runtimes")))


@pytest.fixture(autouse=True)
def _isolated_application_runtime_root(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
):
    """No test reaches the account runtime cache, and no test leaves a runtime running."""

    root = _RUNTIME_SESSION.new_test_root()
    request.node.stash[_RUNTIME_ROOT] = root
    monkeypatch.setenv(ISOLATED_RUNTIME_ROOT_ENVIRONMENT_KEY, str(root))
    return root


@pytest.fixture(autouse=True)
def _dispose_engines_of_the_test():
    """Close the pooled connections of each engine that a test connects first.

    A runtime closes its database when its lifespan ends. Many tests build an application and
    never start it, so nothing else closes the connections of its pool.
    """

    engines: dict[int, Engine] = {}

    def remember(connection) -> None:
        engines.setdefault(id(connection.engine), connection.engine)

    event.listen(Engine, "engine_connect", remember)
    try:
        yield
    finally:
        event.remove(Engine, "engine_connect", remember)
        for engine in engines.values():
            engine.dispose()


@pytest.fixture(autouse=True)
def _models_of_earlier_tests_own_no_table(monkeypatch: pytest.MonkeyPatch):
    """A model that is older than the test does not own a table in it.

    A model of an earlier test stays alive until Python collects it, at a moment that no test
    controls. Until then a model with the same table name gives a warning, which is an error here.
    """

    owners = model_orm._possible_table_owners
    earlier = weakref.WeakSet(model for model, _file in owners())
    monkeypatch.setattr(
        model_orm,
        "_possible_table_owners",
        lambda: tuple(item for item in owners() if item[0] not in earlier),
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item):
    # The test's own patches are undone first, so the leak check runs unpatched code.
    try:
        return (yield)
    finally:
        root = item.stash.get(_RUNTIME_ROOT, None)
        if root is not None:
            _release_runtime_root(root, owner="Test")


@pytest.fixture(scope="module")
def module_application_runtime_root():
    """A private runtime root for runtimes that one module's tests share."""

    root = _RUNTIME_SESSION.new_test_root()
    yield root
    _release_runtime_root(root, owner="Module")


def _release_runtime_root(root: Path, *, owner: str) -> None:
    release = stop_isolated_runtimes(root)
    if release.failures:
        # The root stays, so the session or a later reaper can try again.
        pytest.fail(
            f"{owner} left application runtimes that could not be stopped: {release.failures}"
        )
    shutil.rmtree(root, ignore_errors=True)
    if release.stopped:
        pytest.fail(f"{owner} left application runtimes running: {', '.join(release.stopped)}")
