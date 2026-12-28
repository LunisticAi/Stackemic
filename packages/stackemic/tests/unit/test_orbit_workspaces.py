"""The shared base of the packaged Orbits."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.errors import NotFoundError, ValidationError
from stackemic.orbits import (
    OrbitClient,
    OrbitRequest,
    PathScope,
    WorkspaceOrbit,
    WorkspaceRoot,
    cancellation_requested,
    paths,
    threaded,
)


class SyncNames:
    def __init__(self, root: Path) -> None:
        self.root = root

    def name(self, suffix: str = "") -> str:
        """The folder name."""
        return self.root.name + suffix

    def wait_for_cancellation(self, seen: list[str]) -> None:
        while not cancellation_requested():
            time.sleep(0.005)
        seen.append("stopped")


class Names(OrbitClient[SyncNames]):
    name = threaded(SyncNames.name)
    wait_for_cancellation = threaded(SyncNames.wait_for_cancellation)


class NamesOrbit(WorkspaceOrbit):
    client_type = Names

    def client(self, root, app=None):
        return Names(SyncNames(root))


def _render(orbit: WorkspaceOrbit, project_root: Path, **request) -> dict:
    values = {"route": None, "payload": None, "request": None, "request_ctx": None, **request}
    return orbit.ctx(app=SimpleNamespace(project_root=project_root), **values)


def test_the_client_methods_are_directly_on_the_context(tmp_path: Path) -> None:
    ctx = _render(NamesOrbit("names"), tmp_path)

    assert asyncio.run(ctx["name"]("!")) == tmp_path.name + "!"
    assert ctx["sync"].name() == tmp_path.name


def test_workspace_takes_a_path_or_a_function_of_the_request(tmp_path: Path) -> None:
    folder = tmp_path / "chosen"
    folder.mkdir()
    seen: list[OrbitRequest] = []

    def choose(request: OrbitRequest) -> Path:
        seen.append(request)
        return tmp_path / request.payload["folder"]

    assert _render(NamesOrbit("names", workspace=folder), tmp_path)["sync"].name() == "chosen"
    ctx = _render(
        NamesOrbit("names", workspace=choose),
        tmp_path,
        payload={"folder": "chosen"},
        request_ctx={"tenant": "a"},
    )
    assert seen == []
    assert (ctx["sync"].name(), ctx["sync"].name("2")) == ("chosen", "chosen2")
    assert len(seen) == 1
    assert seen[0].ctx == {"tenant": "a"}


def test_a_missing_workspace_is_an_error(tmp_path: Path) -> None:
    absent = _render(NamesOrbit("names", workspace=tmp_path / "absent"), tmp_path)
    with pytest.raises(NotFoundError, match="not a folder"):
        absent["sync"].name()
    nothing = _render(NamesOrbit("names", workspace=lambda _request: None), tmp_path)
    with pytest.raises(ValidationError, match="returned no path"):
        nothing["sync"].name()


def test_a_client_method_cannot_take_a_mapping_name() -> None:
    class Bad(OrbitClient[SyncNames]):
        items = threaded(SyncNames.name)

    class BadOrbit(WorkspaceOrbit):
        client_type = Bad

    with pytest.raises(TypeError, match="cannot publish items"):
        BadOrbit("bad")


def test_threaded_keeps_the_signature_text_and_returns_errors(tmp_path: Path) -> None:
    def fail(self) -> None:
        raise LookupError("absent")

    client = Names(SyncNames(tmp_path))
    assert Names.name.__doc__ == "The folder name."
    with pytest.raises(LookupError, match="absent"):
        asyncio.run(threaded(fail)(client))


def test_cancellation_waits_until_the_method_stopped(tmp_path: Path) -> None:
    seen: list[str] = []

    async def scenario() -> None:
        task = asyncio.create_task(Names(SyncNames(tmp_path)).wait_for_cancellation(seen))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert seen == ["stopped"]

    asyncio.run(asyncio.wait_for(scenario(), 10))
    assert threading.current_thread() is threading.main_thread()
    assert cancellation_requested() is False


def test_workspace_root_contains_only_its_own_paths(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    (tmp_path / "work-other").mkdir()
    root = WorkspaceRoot(tmp_path / "work")

    assert root.contains(".") and root.contains("a/b") and root.contains(root.path / "a")
    assert not root.contains("..") and not root.contains(tmp_path / "work-other")
    if os.name != "nt":
        (root.path / "out").symlink_to(tmp_path / "work-other")
        assert not root.contains("out/file")


def test_path_scope_includes_and_excludes(tmp_path: Path) -> None:
    scope = PathScope(tmp_path, included=(Path("src"),), excluded=(Path("src/vendor"),))

    assert scope.contains("src/a.py")
    assert not scope.contains("docs/a.md")
    assert not scope.contains("src/vendor/a.py")
    assert not scope.contains("../a.py")
    with pytest.raises(ValueError, match="outside the scope root"):
        PathScope(tmp_path, included=(Path(".."),))


@pytest.mark.parametrize("ignore_case", [True, False])
def test_scopes_follow_the_case_rule_of_the_file_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool
) -> None:
    monkeypatch.setattr(paths, "ignores_case", lambda _root: ignore_case)
    scope = PathScope(tmp_path, excluded=(Path("child"),))

    assert not scope.contains("child/secret.txt")
    assert scope.contains("CHILD/secret.txt") is not ignore_case
    upper = str(tmp_path / "x").replace(tmp_path.name, tmp_path.name.upper())
    assert WorkspaceRoot(tmp_path).contains(upper) is ignore_case


def test_the_case_rule_is_read_from_an_existing_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "Readme").write_text("x")
    real_samefile = os.path.samefile
    expected = (tmp_path / "rEADME").exists()
    paths.ignores_case.cache_clear()
    assert paths.ignores_case(tmp_path) is expected

    paths.ignores_case.cache_clear()
    monkeypatch.setattr(os.path, "samefile", lambda a, b: True)
    assert paths.ignores_case(tmp_path) is True
    monkeypatch.setattr(os.path, "samefile", real_samefile)
    paths.ignores_case.cache_clear()


def test_at_gives_another_folder_in_the_same_request(tmp_path: Path) -> None:
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    ctx = _render(NamesOrbit("names"), tmp_path)

    assert ctx["at"](tmp_path / "one").sync.name() == "one"
    assert asyncio.run(ctx["at"](tmp_path / "two").name()) == "two"


def test_at_resolves_the_workspace_only_for_a_relative_folder(tmp_path: Path) -> None:
    (tmp_path / "work" / "child").mkdir(parents=True)
    seen: list[OrbitRequest] = []

    def choose(request: OrbitRequest) -> Path:
        seen.append(request)
        return tmp_path / "work"

    ctx = _render(NamesOrbit("names", workspace=choose), tmp_path)

    assert ctx["at"](tmp_path / "work").sync.name() == "work"
    assert seen == []
    assert ctx["at"]("child").sync.name() == "child"
    assert (ctx["at"](".").sync.name(), ctx["sync"].name()) == ("work", "work")
    assert len(seen) == 1
    with pytest.raises(NotFoundError, match="not a folder") as error:
        ctx["at"]("absent")
    assert error.value.code == "workspace_not_found"


def test_a_client_method_cannot_be_named_at() -> None:
    class Bad(OrbitClient[SyncNames]):
        at = threaded(SyncNames.name)

    class BadOrbit(WorkspaceOrbit):
        client_type = Bad

    with pytest.raises(TypeError, match="cannot publish at"):
        BadOrbit("bad")
