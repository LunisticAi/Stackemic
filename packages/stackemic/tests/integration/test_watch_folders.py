"""Folder watchers: static and dynamic registration, tenants, overlaps, lazy start."""

from __future__ import annotations

import time
import warnings
from pathlib import Path

import pytest
from stackemic import (
    POST,
    BaseModel,
    FileChange,
    Folder,
    Session,
    Stack,
    WatcherOverlapError,
    tenant_scope,
    watch,
)
from stackemic.core.identity.tenancy import current_tenant
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app

CALLS: list[dict] = []


def _folder(path: str = "projects", **kwargs) -> Folder:
    options = {
        "location": "data",
        "poll_interval": 0.05,
        "settle_seconds": 0.1,
        "max_settle_seconds": 2.0,
    }
    options.update(kwargs)
    return Folder(path, **options)


def _warm(app) -> None:
    """Wait until every folder watcher of the app finished its first scan."""
    from stackemic.runtime.serve.live.folders import FolderHandle

    registry = app._watcher_registry
    assert _wait(
        lambda: all(h.warm for h in registry.handles.values() if isinstance(h, FolderHandle))
    )


def _wait(predicate, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class Projects(Stack(BaseModel)):
    __tablename__ = "watch_folder_projects"
    __route__ = "projects"

    name: str = ""

    @watch(_folder(include=("**/*.json",)))
    def sync_nodes(self) -> None:
        CALLS.append(
            {
                "kind": "static",
                "event": self.ctx.watcher_event,
                "session": Session.require_bound() is not None,
            }
        )

    @POST("write")
    async def write(self, path: str, content: str = "{}"):
        await self.files.write("data", path, content)
        return {"ok": True}

    @POST("mirror")
    def mirror(self, project_id: str):
        self.watchers.sync(
            "mirror",
            {project_id: _folder(f"projects/{project_id}")},
            call=Projects.import_edits,
            payload={"project_id": project_id},
        )
        return {"ok": True}

    @POST("tenant_mirror")
    def tenant_mirror(self, project_id: str):
        self.watchers.sync(
            "tenant_mirror",
            {project_id: _folder(f"projects/{project_id}")},
            call=Projects.import_edits,
            payload={"project_id": project_id},
        )
        return {"ok": True}

    def import_edits(self, project_id: str) -> None:
        CALLS.append(
            {
                "kind": "dynamic",
                "project_id": project_id,
                "event": self.ctx.watcher_event,
                "tenant": current_tenant(),
            }
        )


@pytest.fixture(autouse=True)
def _clear() -> None:
    CALLS.clear()


def _app(tmp_path: Path, stacks=None, **kwargs):
    return make_public_app(
        "watch_folders", stacks=stacks or [Projects], project_root=tmp_path, **kwargs
    )


@pytest.mark.integration
def test_a_static_folder_watcher_runs_once_per_settled_change(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _warm(app)
        response = client.post(
            "/projects/write", json={"path": "projects/a/node.json", "content": "{}"}
        )
        assert response.status_code in (200, 201), response.text
        assert _wait(lambda: len(CALLS) == 1)
        time.sleep(0.4)
    assert len(CALLS) == 1
    event = CALLS[0]["event"]
    assert [(c.path, c.kind) for c in event.changes] == [("a/node.json", "added")]
    assert isinstance(event.changes[0], FileChange)
    assert CALLS[0]["session"] is True


@pytest.mark.integration
def test_a_dynamic_folder_sync_delivers_with_the_payload(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        assert client.post("/projects/mirror", json={"project_id": "p1"}).status_code in (200, 201)
        _warm(app)
        client.post("/projects/write", json={"path": "projects/p1/x.json", "content": "{}"})
        assert _wait(lambda: any(call["kind"] == "dynamic" for call in CALLS))
    dynamic = [call for call in CALLS if call["kind"] == "dynamic"]
    assert dynamic[0]["project_id"] == "p1"
    assert [c.path for c in dynamic[0]["event"].changes] == ["x.json"]


@pytest.mark.integration
def test_a_tenant_scoped_sync_watches_the_tenant_folder(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app):
        with tenant_scope("t1"):
            handle = app._watcher_registry.sync(
                "tenant_mirror",
                {"p1": _folder("projects/p1", tenant="t1")},
                callbacks={
                    "p1": app._watcher_bind_callback(
                        call=Projects.import_edits,
                        namespace="tenant_mirror",
                        name="p1",
                        path=_folder("projects/p1", tenant="t1"),
                        payload={"project_id": "p1"},
                    )
                },
            )["p1"]
        assert str(handle.path).endswith("_tenants/t1/projects/p1")
        _warm(app)
        with tenant_scope("t1"):
            import anyio

            anyio.run(lambda: app.files.write("data", "projects/p1/a.json", b"{}"))
        assert _wait(lambda: any(call["kind"] == "dynamic" for call in CALLS))
    assert [call["tenant"] for call in CALLS if call["kind"] == "dynamic"] == ["t1"]


class _Twice(Stack(BaseModel)):
    __tablename__ = "watch_folder_twice"

    name: str = ""

    @watch(a=_folder("same"), b=_folder("same"))
    def both(self) -> None: ...


class _TwiceStrict(Stack(BaseModel)):
    __tablename__ = "watch_folder_twice_strict"

    name: str = ""

    @watch(a=_folder("same", overlap="error"), b=_folder("same", overlap="error"))
    def both(self) -> None: ...


@pytest.mark.integration
def test_identical_static_declarations_warn_once_at_boot(tmp_path: Path) -> None:
    app = _app(tmp_path, stacks=[_Twice])
    with pytest.warns(UserWarning, match="overlap"):
        with TestClient(app):
            pass


@pytest.mark.integration
def test_overlap_error_makes_boot_raise(tmp_path: Path) -> None:
    app = _app(tmp_path, stacks=[_TwiceStrict])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(WatcherOverlapError):
            with TestClient(app):
                pass


def _make_feed(marker: str):
    """A model class named Feed with the same qualname in a module of its own per marker."""

    class Feed(Stack(BaseModel)):
        __module__ = f"watch_children.{marker}"
        __tablename__ = f"watch_folder_feed_{marker}"
        __route__ = f"feed_{marker}"

        name: str = ""

        @watch(_folder("shared"))
        def seen(self) -> None:
            CALLS.append({"kind": "child", "marker": marker, "event": self.ctx.watcher_event})

    return Feed


def _merged_root(tmp_path: Path):
    from stackemic import Stackemic
    from stackemic.tooling.testing.helpers import testing_database_for

    one = _make_feed("one")
    two = _make_feed("two")
    first = Stackemic("child-one", stacks=[one], database=testing_database_for([one]))
    second = Stackemic("child-two", stacks=[two], database=testing_database_for([two]))
    return make_public_app(
        "watch_folders_root",
        stacks=[Projects],
        project_root=tmp_path,
        apps=[first, second],
        apps_modes={"child-one": "merge", "child-two": "merge"},
    )


@pytest.mark.integration
def test_two_merged_children_with_equal_class_names_both_get_the_event(tmp_path: Path) -> None:
    app = _merged_root(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with TestClient(app) as client:
            _warm(app)
            client.post("/projects/write", json={"path": "shared/a.json", "content": "{}"})
            assert _wait(
                lambda: {c["marker"] for c in CALLS if c["kind"] == "child"} == {"one", "two"}
            )
            time.sleep(0.4)
    children = [c["marker"] for c in CALLS if c["kind"] == "child"]
    assert sorted(children) == ["one", "two"]


@pytest.mark.integration
def test_two_children_watching_one_folder_do_not_warn(tmp_path: Path) -> None:
    app = _merged_root(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        with TestClient(app):
            pass


class _LazyWatch(Stack(BaseModel)):
    __tablename__ = "watch_folder_lazy"
    __route__ = "lazy"

    name: str = ""

    @watch(_folder("lazy"))
    def seen(self) -> None:
        CALLS.append({"kind": "lazy", "event": self.ctx.watcher_event})

    @POST("write", autostart="watchers", watcher=_folder("lazy"))
    async def write(self, path: str):
        await self.files.write("data", path, "{}")
        return {"ok": True}


@pytest.mark.integration
def test_lazy_activation_starts_a_folder_watcher_on_the_first_request(tmp_path: Path) -> None:
    app = _app(tmp_path, stacks=[_LazyWatch])
    with TestClient(app) as client:
        registry = app._watcher_registry
        assert registry.active is False
        client.post("/lazy/write", json={"path": "lazy/a.json"})
        assert registry.active is True
        _warm(app)
        client.post("/lazy/write", json={"path": "lazy/b.json"})
        assert _wait(lambda: any(c["kind"] == "lazy" for c in CALLS))


class _OrbitFeed(Stack(BaseModel)):
    __tablename__ = "watch_folder_orbit_feed"
    __route__ = "orbit_feed"

    name: str = ""

    @watch(_folder("orbit"))
    def seen(self) -> None:
        CALLS.append({"kind": "orbit", "event": self.ctx.watcher_event})


@pytest.mark.integration
def test_an_orbit_watcher_is_registered_under_its_application_key_and_delivers(
    tmp_path: Path,
) -> None:
    from stackemic import Orbit, Stackemic
    from stackemic.core.models.watch_targets import watcher_registry_key
    from stackemic.tooling.testing.helpers import testing_database_for

    app = Stackemic(
        "watch_folders_orbit",
        stacks=[Projects],
        orbits=[Orbit("reporting", stacks=(_OrbitFeed,))],
        database=testing_database_for([Projects, _OrbitFeed]),
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False}},
    )
    with TestClient(app) as client:
        spec = next(
            item
            for item in app._managed_execution.private_registry.all()
            if item.method_name == "seen"
        )
        key = watcher_registry_key(
            spec.application_id, spec.owner_model_id, spec.method_name, "default"
        )
        assert app._watcher_registry.get(key) is not None
        _warm(app)
        client.post("/projects/write", json={"path": "orbit/a.json", "content": "{}"})
        assert _wait(lambda: any(c["kind"] == "orbit" for c in CALLS))
    assert len([c for c in CALLS if c["kind"] == "orbit"]) == 1


class _DirectWatch(Stack(BaseModel)):
    __tablename__ = "watch_folder_direct"
    __route__ = "direct"

    name: str = ""

    @watch(_folder("direct", recursive=False))
    def seen(self) -> None:
        CALLS.append({"kind": "direct", "event": self.ctx.watcher_event})

    @POST("write")
    async def write(self, path: str):
        await self.files.write("data", path, "{}")
        return {"ok": True}

    @POST("mirror")
    def mirror(self):
        self.watchers.sync(
            "direct_mirror",
            {"root": _folder("mirrored", recursive=False)},
            call=_DirectWatch.mirrored,
        )
        return {"ok": True}

    def mirrored(self) -> None:
        CALLS.append({"kind": "mirrored", "event": self.ctx.watcher_event})


@pytest.mark.integration
@pytest.mark.parametrize(("folder", "kind"), [("direct", "direct"), ("mirrored", "mirrored")])
def test_static_and_dynamic_direct_watchers_skip_the_subfolders(
    tmp_path: Path, folder: str, kind: str
) -> None:
    app = _app(tmp_path, stacks=[_DirectWatch])
    with TestClient(app) as client:
        assert client.post("/direct/mirror").status_code in (200, 201)
        _warm(app)
        client.post("/direct/write", json={"path": f"{folder}/sub/deep.json"})
        client.post("/direct/write", json={"path": f"{folder}/near.json"})
        assert _wait(lambda: len(CALLS) == 1)
        time.sleep(0.4)
    assert [call["kind"] for call in CALLS] == [kind]
    assert [(c.path, c.kind) for c in CALLS[0]["event"].changes] == [("near.json", "added")]
