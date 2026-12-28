"""The application files API through endpoints: `self.files` and `app.files`."""

from __future__ import annotations

import pytest
from stackemic import POST, BaseModel, Files, Session, Stack, tenant_scope
from stackemic.core.contracts.config import FileScopeSpec, NetworkScopeSpec, NetworkSpec
from stackemic.files import FileLocationReadOnly, FilesTransactionError
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app

_results: dict[str, object] = {}


class FileProbe(Stack(BaseModel)):
    __tablename__ = "file_probes"

    name: str = ""

    @POST("cycle")
    async def cycle(self):
        await self.files.write("data", "reports/a.json", b'{"a": 1}')
        await self.files.write("data", "reports/b.txt", "text")
        content = await self.files.read("data", "reports/a.json")
        listed = await self.files.list("data", "reports")
        flat = await self.files.list("data", recursive=False)
        existed = await self.files.exists("data", "reports/a.json")
        deleted = await self.files.delete("data", "reports/a.json")
        gone = await self.files.exists("data", "reports/a.json")
        async with self.files.open("data", "reports/b.txt") as handle:
            streamed = await handle.read()
        return {
            "content": content.decode(),
            "listed": list(listed),
            "flat": list(flat),
            "existed": existed,
            "deleted": deleted,
            "gone": gone,
            "streamed": streamed.decode(),
            "path": str(self.files.path("data", "reports/b.txt")),
        }

    @POST("site")
    async def site(self):
        try:
            await self.files.write("site_data", "x.txt", b"x")
        except FileLocationReadOnly:
            return {"error": "read_only"}
        return {"error": None}

    @POST("after_row")
    async def after_row(self, location: str):
        Session.add(FileProbe(name="row"))
        await Session.aflush()
        try:
            await self.files.write(location, "after.txt", b"x")
        except FilesTransactionError:
            return {"error": "transaction"}
        return {"error": None}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("STACKEMIC_FILES_ROOT", raising=False)
    return make_public_app("files_probe", stacks=[FileProbe], mode="dev", project_root=tmp_path)


def _url(path: str) -> str:
    return f"/file_probes/{path}"


def test_an_endpoint_writes_reads_lists_and_deletes(app, tmp_path):
    with TestClient(app) as client:
        response = client.post(_url("cycle"))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["content"] == '{"a": 1}'
    assert body["listed"] == ["reports/a.json", "reports/b.txt"]
    assert body["flat"] == []
    assert body["existed"] is True and body["deleted"] is True and body["gone"] is False
    assert body["streamed"] == "text"
    assert body["path"] == str(tmp_path / ".stackemic/files/data/reports/b.txt")


def test_path_lives_under_the_dev_files_folder(app, tmp_path):
    assert app.files.path("data", "a/b.txt") == tmp_path / ".stackemic/files/data/a/b.txt"


async def test_a_tenant_scope_writes_below_the_tenants_folder(app, tmp_path):
    with tenant_scope("t1"):
        info = await app.files.write("data", "t.txt", b"tenant")
        assert info.path == "t.txt"
        assert await app.files.read("data", "t.txt") == b"tenant"
    base = tmp_path / ".stackemic/files/data"
    assert (base / "_tenants/t1/t.txt").read_bytes() == b"tenant"
    assert not (base / "t.txt").exists()
    assert await app.files.list("data") == ()


def test_a_site_location_is_read_only(app):
    with TestClient(app) as client:
        response = client.post(_url("site"))
    assert response.json() == {"error": "read_only"}


def _share_data(app) -> None:
    # The scopes that bind_network_scopes gives a node in the network mode: data is shared.
    app.files.bind_scopes(
        NetworkSpec(
            mode="network",
            files=(FileScopeSpec("data", "", NetworkScopeSpec("multi_writer", "mode")),),
        )
    )


def test_a_shared_file_refuses_a_write_after_a_row(app):
    _share_data(app)
    with TestClient(app) as client:
        response = client.post(_url("after_row"), json={"location": "data"})
    assert response.status_code == 201, response.text
    assert response.json() == {"error": "transaction"}


def test_a_local_file_accepts_a_write_after_a_row(app):
    _share_data(app)
    with TestClient(app) as client:
        response = client.post(_url("after_row"), json={"location": "cache"})
    assert response.json() == {"error": None}


def test_without_a_network_every_location_accepts_a_write_after_a_row(app):
    with TestClient(app) as client:
        response = client.post(_url("after_row"), json={"location": "data"})
    assert response.json() == {"error": None}


def test_files_must_be_a_files_instance(tmp_path):
    with pytest.raises(TypeError, match="requires a Files instance"):
        make_public_app("bad_files", stacks=[FileProbe], files="/tmp", project_root=tmp_path)


def test_files_root_setting_moves_every_location(tmp_path):
    app = make_public_app(
        "root_files",
        stacks=[FileProbe],
        files=Files(root=tmp_path / "elsewhere"),
        project_root=tmp_path,
    )
    assert app.files.path("data", "a.txt") == tmp_path / "elsewhere/data/a.txt"


async def test_uninstall_waits_for_the_lock_of_a_write_to_the_same_path(app):
    import asyncio

    await app.files.write("data", "sync/a.txt", b"one")
    parts = ("sync", "a.txt")
    lock = app.files._lock("data", parts)
    await lock.acquire()
    try:
        task = asyncio.create_task(app.files.uninstall("data", parts))
        await asyncio.sleep(0.05)
        assert not task.done()
    finally:
        lock.release()
    assert await task is True
    assert not await app.files.exists("data", "sync/a.txt")
