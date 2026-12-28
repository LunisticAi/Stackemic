"""An endpoint answers and commits in a pool worker as it does in the main process."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
import sys
import textwrap
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.runtime.workers import remote
from stackemic.runtime.workers.source import load_worker_pools
from stackemic.runtime.workers.wire import snapshot_request

_APP = textwrap.dedent(
    """
    import asyncio
    import os
    import time
    from pathlib import Path

    from pydantic import BaseModel as Schema
    from sqlalchemy import event

    from stackemic import (
        DELETE,
        GET,
        POST,
        BaseModel,
        DownloadFile,
        Session,
        Stack,
        Stackemic,
        UploadFile,
    )
    from stackemic.core.errors import NotFoundError, PermissionDeniedError
    from stackemic.core.execution.policies import PolicyPlugin
    from stackemic.core.identity.tenancy import current_tenant, set_current_tenant
    from stackemic.databases import SQLite
    from stackemic.plugins.idempotency import Idempotency
    from stackemic.plugins.ratelimit import RateLimit
    from stackemic.schema import Integer, Mapped, String, mapped_column
    from stackemic.workers import current_worker

    HERE = Path(__file__).parent


    def _load(refuses_in_worker: bool) -> str:
        if (current_worker() is not None) is refuses_in_worker:
            raise ValueError("no such value here")
        return "loaded"


    class OneSided:
        # A value that one of the two processes cannot read.

        def __init__(self, refuses_in_worker: bool) -> None:
            self.refuses_in_worker = refuses_in_worker

        def __reduce__(self) -> tuple:
            return _load, (self.refuses_in_worker,)


    class DomainError(Exception):
        code = "refused"


    class Where(Schema):
        worker: bool


    def _here() -> dict:
        return {"worker": current_worker() is not None}


    def _add(text: str) -> None:
        Session.get().add(Note(text=text))
        Session.get().flush()


    class Note(Stack(BaseModel)):
        __tablename__ = "notes"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        text: Mapped[str] = mapped_column(String)

        @GET("echo/{n}")
        def echo(self, n: int) -> dict:
            return {"n": n, **_here()}

        @GET("later")
        async def later(self) -> dict:
            await asyncio.sleep(0)
            return _here()

        @GET("declared")
        def declared(self) -> Where:
            return {**_here(), "secret": "hidden"}

        @POST("")
        def create(self, text: str) -> dict:
            _add(text)
            return {"text": text, **_here()}

        @DELETE("{note_id}")
        def remove(self, note_id: int) -> None:
            _add(f"removed {note_id} {current_worker() is not None}")

        @GET("wait")
        async def wait(self) -> dict:
            (HERE / "waiting").write_text("yes")
            await asyncio.sleep(60)
            return _here()

        @GET("unreadable")
        def unreadable(self) -> dict:
            return {"value": OneSided(refuses_in_worker=False)}

        @GET("missing")
        def missing(self) -> dict:
            raise NotFoundError("No such note.")

        @POST("mapped")
        def mapped(self, text: str) -> dict:
            _add(text)
            raise DomainError("Refused.")

        @POST("broken")
        def broken(self, text: str) -> dict:
            _add(text)
            raise RuntimeError("secret detail")

        @GET("refused")
        def refused(self) -> dict:
            (HERE / "ran").write_text("yes")
            return _here()

        @GET("limited", rate_limit="10/minute")
        def limited(self) -> dict:
            return _here()

        @GET("tenant")
        def tenant(self) -> dict:
            return {"tenant": current_tenant(), **_here()}

        @POST("policy")
        def policy(self, text: str, explode: bool = False) -> dict:
            _add(text)
            return _here()

        @POST("once", idempotency={"scope": "application"})
        def once(self, text: str, crash: str = "") -> dict:
            if crash and not (HERE / f"crashed-{crash}").exists():
                (HERE / f"crashed-{crash}").write_text("yes")
                if crash == "before-handled":
                    os._exit(3)
                event.listen(Session.get(), crash, lambda _session: os._exit(3))
            _add(text)
            return _here()

        @POST("plain")
        def plain(self, text: str, crash: str) -> dict:
            _add(text)
            if crash == "before-handled":
                os._exit(3)
            if crash == "explicit":
                Session.commit()
                os._exit(3)
            event.listen(Session.get(), "before_commit", lambda _session: os._exit(3))
            return _here()

        @POST("slow", resilience={"timeout_seconds": 0.5})
        def slow(self, text: str) -> dict:
            _add(text)
            time.sleep(1.5)
            return _here()

        @GET("nap")
        def nap(self) -> dict:
            time.sleep(2)
            return {"mine": True}

        @POST("upload")
        async def upload(self, file: UploadFile) -> dict:
            body = await file.read()
            return {"name": file.filename, "body": body.decode(), **_here()}

        @GET("download")
        def download(self) -> DownloadFile:
            worker = str(current_worker() is not None).encode()
            return DownloadFile.from_bytes(worker, filename="where.txt")

        @POST("nested")
        def nested(self, text: str, fail: bool = False) -> dict:
            api.stack(Note).create(text=f"{text} sync")
            if fail:
                raise NotFoundError("Undo both.")
            return _here()

        @POST("anested")
        async def anested(self, text: str, fail: bool = False) -> dict:
            await api.astack(Note).create(text=f"{text} async")
            if fail:
                raise NotFoundError("Undo both.")
            return _here()


    class Explode(PolicyPlugin):
        name = "explode"

        def after(self, context, config):
            if context.payload.get("explode"):
                raise NotFoundError("Post policy refused.")


    def authorize(route_spec, request, config) -> None:
        headers = getattr(request, "headers", {})  # a stack call has no transport request
        if headers.get("x-refused"):
            raise PermissionDeniedError("denied")
        if tenant := headers.get("x-tenant"):
            set_current_tenant(tenant)


    def build(debug_errors: bool = False) -> Stackemic:
        return Stackemic(
            "execution-probe",
            stacks=[Note],
            plugins=[
                Idempotency(),
                RateLimit(limiter=lambda *_: {"X-RateLimit-Limit": "10"}),
            ],
            database=SQLite(str(HERE / "app.db"), busy_timeout_seconds=0.5),
            mode="dev",
            prefix="/api",
            debug_errors=debug_errors,
            schema_management={"mode": "bootstrap"},
            auth_policy=authorize,
            policy_plugins=[Explode()],
            policy_defaults={"auth": {"enabled": True}, "explode": {"enabled": True}},
            error_mappings={DomainError: {"status": 422}},
        )


    api = build(debug_errors=bool(os.environ.get("PROBE_DEBUG_ERRORS")))
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("notes", endpoints=["Note.*"], processes=1)
    """
)


class Probe:
    def __init__(self, directory: Path, pooled: bool) -> None:
        self.directory = directory
        self.pooled = pooled

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[httpx.AsyncClient]:
        api = importlib.import_module("app").api
        async with application_lifespan_for(api).lifespan(api.app):
            if self.pooled:
                load_worker_pools(api)
                await api.workers.start()
            try:
                transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://probe"
                ) as client:
                    yield client
            finally:
                await api.workers.stop()

    def texts(self) -> list[str]:
        with closing(sqlite3.connect(self.directory / "app.db")) as database:
            return [text for (text,) in database.execute("SELECT text FROM notes ORDER BY id")]


def _probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pooled: bool) -> Iterator[Probe]:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    yield Probe(tmp_path, pooled)
    sys.modules.pop("app", None)


@pytest.fixture(params=[False, True], ids=["main", "pool"])
def probe(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Probe]:
    yield from _probe(tmp_path, monkeypatch, request.param)


@pytest.fixture
def pooled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Probe]:
    yield from _probe(tmp_path, monkeypatch, True)


async def test_reads_answer_in_the_selected_process(probe: Probe) -> None:
    async with probe.serve() as client:
        echo = await client.get("/api/notes/echo/7")
        later = await client.get("/api/notes/later")
        declared = await client.get("/api/notes/declared")

    assert (echo.status_code, echo.json()) == (200, {"n": 7, "worker": probe.pooled})
    assert (later.status_code, later.json()) == (200, {"worker": probe.pooled})
    assert (declared.status_code, declared.json()) == (
        200,
        {"worker": probe.pooled, "secret": "hidden"},
    )


async def test_writes_commit(probe: Probe) -> None:
    async with probe.serve() as client:
        created = await client.post("/api/notes", json={"text": "one"})
        removed = await client.delete("/api/notes/4")

    assert (created.status_code, created.json()) == (201, {"text": "one", "worker": probe.pooled})
    assert (removed.status_code, removed.content) == (204, b"")
    assert probe.texts() == ["one", f"removed 4 {probe.pooled}"]


async def test_errors_keep_their_status_and_roll_back(probe: Probe) -> None:
    async with probe.serve() as client:
        missing = await client.get("/api/notes/missing")
        mapped = await client.post("/api/notes/mapped", json={"text": "mapped"})
        broken = await client.post("/api/notes/broken", json={"text": "broken"})
        policy = await client.post("/api/notes/policy", json={"text": "policy", "explode": True})

    assert (missing.status_code, missing.json()["detail"]["message"]) == (404, "No such note.")
    assert (mapped.status_code, mapped.json()["detail"]["message"]) == (422, "Refused.")
    assert broken.status_code == 500
    assert "secret detail" not in broken.text
    assert (policy.status_code, policy.json()["detail"]["message"]) == (
        404,
        "Post policy refused.",
    )
    assert probe.texts() == []


async def test_debug_errors_show_the_detail(probe: Probe, monkeypatch) -> None:
    monkeypatch.setenv("PROBE_DEBUG_ERRORS", "1")
    async with probe.serve() as client:
        broken = await client.post("/api/notes/broken", json={"text": "broken"})

    assert broken.status_code == 500
    assert "secret detail" in broken.text


async def test_admission_stays_in_the_main_process(probe: Probe) -> None:
    async with probe.serve() as client:
        refused = await client.get("/api/notes/refused", headers={"x-refused": "1"})
        limited = await client.get("/api/notes/limited")
        tenant = await client.get("/api/notes/tenant", headers={"x-tenant": "acme"})

    assert refused.status_code == 403
    assert not (probe.directory / "ran").exists()
    assert limited.headers["x-ratelimit-limit"] == "10"
    assert tenant.json() == {"tenant": "acme", "worker": probe.pooled}


async def test_a_busy_database_at_commit_stores_nothing(probe: Probe) -> None:
    async with probe.serve() as client:
        with closing(sqlite3.connect(probe.directory / "app.db")) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM notes").fetchall()
            busy = await client.post("/api/notes", json={"text": "busy"})

    assert busy.status_code == 503
    assert probe.texts() == []


async def test_an_idempotent_request_replays(probe: Probe) -> None:
    async with probe.serve() as client:
        headers = {"Idempotency-Key": "one"}
        first = await client.post("/api/notes/once", json={"text": "once"}, headers=headers)
        second = await client.post("/api/notes/once", json={"text": "once"}, headers=headers)

    assert first.json() == second.json() == {"worker": probe.pooled}
    assert second.headers["idempotency-replayed"] == "true"
    assert probe.texts() == ["once"]


async def test_files_travel_both_ways(probe: Probe) -> None:
    async with probe.serve() as client:
        uploaded = await client.post("/api/notes/upload", files={"file": ("a.txt", b"bytes")})
        downloaded = await client.get("/api/notes/download")

    assert uploaded.json() == {"name": "a.txt", "body": "bytes", "worker": probe.pooled}
    assert downloaded.content == str(probe.pooled).encode()
    assert "where.txt" in downloaded.headers["content-disposition"]


@pytest.mark.parametrize(("path", "kind"), [("/nested", "sync"), ("/anested", "async")])
async def test_nested_calls_share_the_transaction(probe: Probe, path: str, kind: str) -> None:
    async with probe.serve() as client:
        kept = await client.post(f"/api/notes{path}", json={"text": "kept"})
        undone = await client.post(f"/api/notes{path}", json={"text": "undone", "fail": True})

    assert (kept.status_code, undone.status_code) == (201, 404)
    assert probe.texts() == [f"kept {kind}"]


@pytest.mark.parametrize(
    ("crash", "status", "code", "stored"),
    [
        ("before-handled", 503, "worker_crashed", []),
        ("finish", 500, "worker_outcome_unknown", []),
        ("explicit", 500, "worker_outcome_unknown", ["lost"]),
    ],
)
async def test_a_lost_worker_says_what_is_known(
    pooled: Probe, crash: str, status: int, code: str, stored: list[str]
) -> None:
    async with pooled.serve() as client:
        lost = await client.post("/api/notes/plain", json={"text": "lost", "crash": crash})
        replaced = await client.get("/api/notes/echo/1")

    assert (lost.status_code, lost.json()["detail"]["code"]) == (status, code)
    assert replaced.status_code == 200
    assert pooled.texts() == stored


async def test_a_stop_during_a_call_gives_a_retryable_error(pooled: Probe) -> None:
    async with pooled.serve() as client:
        waiting = asyncio.create_task(client.get("/api/notes/wait"))
        while not (pooled.directory / "waiting").exists():
            await asyncio.sleep(0.02)
        await importlib.import_module("app").api.workers.stop()
        stopped = await waiting

    assert (stopped.status_code, stopped.json()["detail"]["code"]) == (503, "worker_crashed")


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ("route", 404, "not_found"),
        ("request", 500, "internal_error"),
        ("value", 500, "worker_value_not_transferable"),
    ],
)
async def test_a_call_that_the_worker_cannot_start_fails_at_once(
    pooled: Probe, monkeypatch: pytest.MonkeyPatch, change: str, status: int, code: str
) -> None:
    def changed(request, codec):
        snapshot = snapshot_request(request, codec)
        if change == "route":
            return replace(snapshot, route_id="gone")
        if change == "request":
            return None
        value = importlib.import_module("app").OneSided(refuses_in_worker=True)
        return replace(snapshot, payload={"text": value})

    async with pooled.serve() as client:
        with monkeypatch.context() as patch:
            patch.setattr(remote, "snapshot_request", changed)
            failed = await client.post("/api/notes/slow", json={"text": "never"})
        after = await client.get("/api/notes/echo/1")

    assert (failed.status_code, failed.json()["detail"]["code"]) == (status, code)
    assert after.status_code == 200


async def test_a_result_that_the_main_process_cannot_read_names_the_endpoint(
    pooled: Probe,
) -> None:
    async with pooled.serve() as client:
        failed = await client.get("/api/notes/unreadable")
        after = await client.get("/api/notes/echo/1")
        restarted = importlib.import_module("app").api.workers.snapshot()["notes"][
            "restarted_total"
        ]

    detail = failed.json()["detail"]
    assert (failed.status_code, detail["code"]) == (500, "worker_value_not_transferable")
    assert "Note.unreadable" in detail["message"]
    assert (after.status_code, restarted) == (200, 0)


@pytest.mark.parametrize("crash", ["before-handled", "before_commit", "after_commit"])
async def test_an_idempotent_retry_after_a_crash_writes_one_row(pooled: Probe, crash: str) -> None:
    async with pooled.serve() as client:
        headers = {"Idempotency-Key": "retry"}
        body = {"text": "once", "crash": crash}
        lost = await client.post("/api/notes/once", json=body, headers=headers)
        retried = await client.post("/api/notes/once", json=body, headers=headers)

    assert lost.status_code in {500, 503}
    assert retried.status_code == 201
    assert pooled.texts() == ["once"]


async def test_a_timeout_writes_nothing_later(probe: Probe) -> None:
    async with probe.serve() as client:
        slow = await client.post("/api/notes/slow", json={"text": "late"})
        await asyncio.sleep(1.5)

    assert (slow.status_code, slow.json()["detail"]["code"]) == (503, "request_timeout")
    assert probe.texts() == []


async def test_a_deadline_that_the_worker_sees_first_keeps_the_worker_busy(
    pooled: Probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    send_call = remote._send_call

    def send_with_less_time(executor, call, shape, request, deadline):
        send_call(executor, call, shape, request, deadline - 0.3)

    monkeypatch.setattr(remote, "_send_call", send_with_less_time)
    async with pooled.serve() as client:
        slow = await client.post("/api/notes/slow", json={"text": "late"})
        # The only worker still runs the handler of the first call when this call arrives.
        mine = await client.get("/api/notes/nap")
        kept = await client.post("/api/notes", json={"text": "kept"})

    assert (slow.status_code, slow.json()["detail"]["code"]) == (503, "request_timeout")
    assert (mine.status_code, mine.json()) == (200, {"mine": True})
    assert kept.status_code == 201, kept.text
    assert pooled.texts() == ["kept"]
