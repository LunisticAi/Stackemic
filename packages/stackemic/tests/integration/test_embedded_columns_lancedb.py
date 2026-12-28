from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import Boolean, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import (
    GET,
    POST,
    BaseModel,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    tenant_scope,
)
from stackemic.adapters.lancedb import LanceDB
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder, Embeddings
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.runtime.boot.assemble import initialize_runtime_on_startup
from stackemic.runtime.jobs.schema import JOBS_TABLE
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.vectors import Embedded, Vectors

_EMBEDDER = DeterministicEmbedder(dimensions=3)


class Document(Stack(BaseModel)):
    __tablename__ = "embedded_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")
    status: Mapped[str] = mapped_column(String(20), default="draft")

    @POST("add")
    def add_document(self, title: str, body: str) -> dict:
        row = Document(title=title, body=body)
        Session.add(row)
        Session.flush()
        return {"id": row.id}

    @POST("add_then_fail")
    def add_then_fail(self, title: str, body: str) -> dict:
        Session.add(Document(title=title, body=body))
        Session.flush()
        raise RuntimeError("the request fails after its flush")

    @POST("rename")
    def rename(self, id: int, title: str) -> dict:
        Session.get_one(Document, id).title = title
        return {"id": id}

    @POST("set_status")
    def set_status(self, id: int, status: str) -> dict:
        Session.get_one(Document, id).status = status
        return {"id": id}

    @POST("remove")
    def remove(self, id: int) -> dict:
        Session.delete(Session.get_one(Document, id))
        return {"id": id}

    @GET("search")
    async def search(self, q: str) -> list:
        matches = await Vectors.resource(Document).query(query=q).limit(1).records()
        return [{"id": match.record.id, "title": match.record.title} for match in matches]

    @POST("backfill")
    async def run_backfill(self) -> dict:
        result = await Vectors.backfill(Document)
        return {
            "embedded": result.embedded,
            "unchanged": result.unchanged,
            "deleted": result.deleted,
        }

    @POST("rebuild")
    async def run_rebuild(self) -> dict:
        result = await Vectors.rebuild(Document)
        return {"rows": result.rows, "resumed": result.resumed}


class CustomText(Stack(BaseModel)):
    __tablename__ = "embedded_custom_text"
    __embedded__ = {"semantic": {"text": lambda row: f"# {row.title}\n\n{row.body}"}}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")

    @POST("add")
    def add_row(self, title: str, body: str) -> dict:
        Session.add(CustomText(title=title, body=body))
        return {}


class TenantNote(Stack(BaseModel)):
    __tablename__ = "embedded_tenant_notes"
    __tenant_key__ = "tenant_id"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40))
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")

    @POST("add")
    def add_note(self, tenant_id: str, body: str) -> dict:
        Session.add(TenantNote(tenant_id=tenant_id, body=body))
        return {}

    @POST("remove_all")
    def remove_all(self) -> dict:
        for note in Session.query(TenantNote).all():
            Session.delete(note)
        return {}


class UuidDocument(Stack(BaseModel)):
    __tablename__ = "embedded_uuid_documents"

    id: uuid.UUID
    title: Mapped[str] = Embedded(mapped_column(String(200)), "semantic")

    @POST("seed")
    def seed(self, titles: list[str]) -> dict:
        Session.add_all([UuidDocument(title=title) for title in titles])
        return {}

    @POST("backfill")
    async def run_uuid_backfill(self) -> dict:
        result = await Vectors.backfill(UuidDocument, page_size=2)
        return {"embedded": result.embedded, "unchanged": result.unchanged}


def _app(tmp_path: Path, embedder: DeterministicEmbedder = _EMBEDDER) -> Stackemic:
    return Stackemic(
        "embedded-columns",
        stacks=[Document, CustomText, TenantNote],
        database=SQLite(str(tmp_path / "documents.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False}},
        jobs={},
        vectors=LanceDB(uri=str(tmp_path / "lancedb")),
        embeddings={"semantic": embedder},
    )


async def _drain(app: Stackemic) -> int:
    ran = 0
    while await app.jobs.run_once():
        ran += 1
    return ran


def _path(app: Stackemic, method_name: str) -> str:
    return next(route.path for route in app.config.routes if route.method_name == method_name)


def _jobs(app: Stackemic) -> int:
    with app.database_runtime.session_local() as session:
        return session.execute(text(f"select count(*) from {JOBS_TABLE.name}")).scalar_one()


def _execute_sql(app: Stackemic, statement: str) -> None:
    # The test runs on the loop that served its astack calls, so it writes in a thread.
    with app.database_runtime.session_local() as session:
        session.execute(text(statement))
        session.commit()


def _vectors(app: Stackemic, table: str) -> list[dict]:
    try:
        return app.vector_backend.table(table).to_arrow().to_pylist()
    except ValueError:
        return []


class _Running:
    """Boot the runtime without a worker loop so a test controls when jobs run."""

    def __init__(self, app: Stackemic) -> None:
        self.app = app

    async def __aenter__(self) -> Stackemic:
        await initialize_runtime_on_startup(self.app)
        await self.app._managed_execution.start()
        self._bindings = (
            Vectors.use(self.app.vector_backend),
            Embeddings.use(self.app.embedding_runtime),
        )
        for binding in self._bindings:
            binding.__enter__()
        return self.app

    async def __aexit__(self, *_exc: object) -> None:
        for binding in reversed(self._bindings):
            binding.__exit__(None, None, None)
        await self.app._managed_execution.stop()


@pytest.mark.integration
def test_an_inserted_row_becomes_searchable_through_the_running_job_worker(tmp_path: Path) -> None:
    app = _app(tmp_path)

    with TestClient(app.app) as client:
        created = client.post(
            _path(app, "add_document"), json={"title": "Quantum", "body": "physics"}
        )
        assert created.status_code == 201, created.text
        client.post(_path(app, "add_document"), json={"title": "Cooking", "body": "pasta"})

        async def wait() -> list:
            for _ in range(200):
                found = client.get(_path(app, "search"), params={"q": "Quantum\n\nphysics"}).json()
                if isinstance(found, list) and found:
                    return found
                await asyncio.sleep(0.05)
            return []

        found = asyncio.run(wait())

    assert found == [{"id": created.json()["id"], "title": "Quantum"}]


@pytest.mark.integration
async def test_a_failed_request_leaves_no_job_and_no_vector(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        with pytest.raises(Exception, match="after its flush"):
            await app.astack(Document).add_then_fail(title="Ghost", body="never committed")

        assert _jobs(app) == 0
        assert await _drain(app) == 0
    assert _vectors(app, "embedded_documents__semantic") == []


@pytest.mark.integration
async def test_updates_re_embed_only_when_an_embedded_column_changes(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        row_id = (await app.astack(Document).add_document(title="One", body="text"))["id"]
        assert await _drain(app) == 1
        first = {row["id"]: row for row in _vectors(app, "embedded_documents__semantic")}

        await app.astack(Document).set_status(id=row_id, status="published")
        assert _jobs(app) == 1  # the earlier job only; a status change enqueues nothing
        assert await _drain(app) == 0

        await app.astack(Document).rename(id=row_id, title="Two")
        assert await _drain(app) == 1
        second = {row["id"]: row for row in _vectors(app, "embedded_documents__semantic")}

    assert set(first) == set(second) == {str(row_id)}
    assert first[str(row_id)]["source_hash"] != second[str(row_id)]["source_hash"]
    assert first[str(row_id)]["text"] == "One\n\ntext"
    assert second[str(row_id)]["text"] == "Two\n\ntext"


@pytest.mark.integration
async def test_a_deleted_row_loses_its_vector(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        keep = (await app.astack(Document).add_document(title="Keep", body="a"))["id"]
        drop = (await app.astack(Document).add_document(title="Drop", body="b"))["id"]
        await _drain(app)
        await app.astack(Document).remove(id=drop)
        await _drain(app)

    assert {row["id"] for row in _vectors(app, "embedded_documents__semantic")} == {str(keep)}


@pytest.mark.integration
async def test_the_text_option_composes_the_embedded_text(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        await app.astack(CustomText).add_row(title="Head", body="Tail")
        await _drain(app)

    (row,) = _vectors(app, "embedded_custom_text__semantic")
    assert row["text"] == "# Head\n\nTail"
    assert row["vector"] == pytest.approx(_EMBEDDER.embed(["# Head\n\nTail"]).vectors[0])


def _insert_notes(app: Stackemic, *rows: tuple[str, str]) -> None:
    with app.database_runtime.session_local() as session:
        for tenant, body in rows:
            session.execute(
                text(
                    "insert into embedded_tenant_notes (tenant_id, body, created_at, updated_at) "
                    "values (:tenant, :body, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                ),
                {"tenant": tenant, "body": body},
            )
        session.commit()


@pytest.mark.integration
async def test_tenant_scoped_vectors_are_found_only_for_their_tenant(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        _insert_notes(app, ("t1", "alpha"), ("t2", "beta"))
        with app.database_runtime.session_local() as session, Session.use(session):
            result = await Vectors.backfill(TenantNote)

        rows = _vectors(app, "embedded_tenant_notes__semantic")
        with tenant_scope("t1"):
            mine = await Vectors.resource(TenantNote).query(query="alpha").limit(5).search()
        with tenant_scope("t3"):
            other = await Vectors.resource(TenantNote).query(query="alpha").limit(5).search()

    assert result.embedded == 2
    assert {row["tenant_id"] for row in rows} == {"t1", "t2"}
    assert len(mine.results) == 1
    assert other.results == []


@pytest.mark.integration
async def test_the_sync_job_removes_the_vector_of_a_deleted_tenant_row(tmp_path: Path) -> None:
    from stackemic.vectors.embedded_sync import sync_rows

    app = _app(tmp_path)
    async with _Running(app):
        _insert_notes(app, ("t1", "alpha"), ("t2", "beta"))
        with app.database_runtime.session_local() as session, Session.use(session):
            await Vectors.backfill(TenantNote)
        with app.database_runtime.session_local() as session:
            session.execute(text("delete from embedded_tenant_notes where tenant_id = 't1'"))
            session.commit()

        await sync_rows(app, TenantNote, "semantic", [], ["1"], {"1": "t1"})

    assert {row["tenant_id"] for row in _vectors(app, "embedded_tenant_notes__semantic")} == {"t2"}


def test_the_outbox_payload_names_ids_deleted_ids_and_deleted_tenants(monkeypatch) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.vectors import embedded_sync

    enqueued: list[tuple[object, dict, str]] = []

    class Jobs:
        def enqueue_framework(self, operation, payload, *, idempotency_key):
            enqueued.append((operation, payload, idempotency_key))

    class Instance:
        jobs = Jobs()

    engine = create_engine("sqlite://")
    TenantNote.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    embedded_sync.install_embedded_outbox(factory, Instance(), lambda: True)

    with factory() as session:
        session.add_all(
            [
                TenantNote(id=1, tenant_id="t1", body="one"),
                TenantNote(id=2, tenant_id="t2", body="two"),
            ]
        )
        session.commit()
        session.get(TenantNote, 1).body = "changed"
        session.commit()
        session.delete(session.get(TenantNote, 2))
        session.commit()

    payloads = [payload for _, payload, _ in enqueued]
    assert payloads == [
        {"index": "semantic", "ids": ["1", "2"], "deleted": []},
        {"index": "semantic", "ids": ["1"], "deleted": []},
        {"index": "semantic", "ids": [], "deleted": ["2"], "deleted_tenants": {"2": "t2"}},
    ]
    assert all(getattr(op, "__name__", None) == "embedded_index_sync" for op, _, _ in enqueued)
    assert len({key for _, _, key in enqueued}) == 3


@pytest.mark.integration
async def test_backfill_embeds_missing_rows_and_then_changes_nothing(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        await app.astack(Document).add_document(title="Seen", body="by the outbox")
        await _drain(app)
        await asyncio.to_thread(
            _execute_sql,
            app,
            "insert into embedded_documents (title, body, status, created_at, updated_at) "
            "values ('Raw', 'sql', 'draft', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
        )
        assert len(_vectors(app, "embedded_documents__semantic")) == 1

        first = await app.astack(Document).run_backfill()
        second = await app.astack(Document).run_backfill()

    assert first == {"embedded": 1, "unchanged": 1, "deleted": 0}
    assert second == {"embedded": 0, "unchanged": 2, "deleted": 0}
    assert len(_vectors(app, "embedded_documents__semantic")) == 2


@pytest.mark.integration
async def test_backfill_reads_every_page_of_a_model_with_a_uuid_id(tmp_path: Path) -> None:
    app = Stackemic(
        "embedded-uuid",
        stacks=[UuidDocument],
        database=SQLite(str(tmp_path / "documents.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False}},
        jobs={},
        vectors=LanceDB(uri=str(tmp_path / "lancedb")),
        embeddings={"semantic": _EMBEDDER},
    )
    async with _Running(app):
        await app.astack(UuidDocument).seed(titles=["a", "b", "c", "d", "e"])
        first = await app.astack(UuidDocument).run_uuid_backfill()
        second = await app.astack(UuidDocument).run_uuid_backfill()

    assert first == {"embedded": 5, "unchanged": 0}
    assert second == {"embedded": 0, "unchanged": 5}
    stored = _vectors(app, "embedded_uuid_documents__semantic")
    assert len({uuid.UUID(row["id"]) for row in stored}) == 5


@pytest.mark.integration
async def test_backfill_removes_vectors_without_a_row(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        row_id = (await app.astack(Document).add_document(title="Soon gone", body="x"))["id"]
        await _drain(app)
        await asyncio.to_thread(
            _execute_sql, app, f"delete from embedded_documents where id = {row_id}"
        )

        result = await app.astack(Document).run_backfill()

    assert result == {"embedded": 0, "unchanged": 0, "deleted": 1}
    assert _vectors(app, "embedded_documents__semantic") == []


@pytest.mark.integration
async def test_rebuild_works_for_an_embedded_index(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        for number in range(3):
            await app.astack(Document).add_document(title=f"Doc {number}", body="body")
        await _drain(app)
        unchanged = await app.astack(Document).run_rebuild()

    changed = _app(tmp_path, DeterministicEmbedder(dimensions=3, document_prefix="d: "))
    async with _Running(changed):
        result = await changed.astack(Document).run_rebuild()

    assert unchanged == {"rows": 0, "resumed": False}
    assert result == {"rows": 3, "resumed": False}
    assert len(_vectors(changed, "embedded_documents__semantic")) == 3


def test_raw_writes_outside_stackemic_enqueue_nothing(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> int:
        async with _Running(app):
            with app.database_runtime.session_local() as session:
                session.add(Document(title="Outside", body="management"))
                session.commit()
            return _jobs(app)

    assert asyncio.run(run()) == 0


@pytest.mark.integration
async def test_concurrent_sync_jobs_of_one_index_keep_the_latest_text(
    tmp_path: Path, monkeypatch
) -> None:
    from stackemic.embeddings.runtime import EmbeddingRuntime
    from stackemic.vectors.embedded_sync import sync_rows

    app = _app(tmp_path)
    async with _Running(app):
        row_id = (await app.astack(Document).add_document(title="One", body="text"))["id"]
        await _drain(app)

        original = EmbeddingRuntime.embed
        first_started = asyncio.Event()
        release = asyncio.Event()
        calls = {"count": 0}

        async def embed(self, name, texts, *, role):
            calls["count"] += 1
            if calls["count"] == 1:
                first_started.set()
                await release.wait()
            return await original(self, name, texts, role=role)

        monkeypatch.setattr(EmbeddingRuntime, "embed", embed)

        # The first job reads "One" and waits in the embedder.
        stale = asyncio.create_task(sync_rows(app, Document, "semantic", [str(row_id)], []))
        await first_started.wait()
        await app.astack(Document).rename(id=row_id, title="Two")
        # The second job starts after the commit of "Two".
        fresh = asyncio.create_task(sync_rows(app, Document, "semantic", [str(row_id)], []))
        await asyncio.wait({fresh}, timeout=1.0)
        release.set()
        await asyncio.gather(stale, fresh)

    (row,) = _vectors(app, "embedded_documents__semantic")
    assert row["text"] == "Two\n\ntext"


@pytest.mark.integration
async def test_backfill_removes_the_vectors_of_a_tenant_without_rows(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _Running(app):
        _insert_notes(app, ("t1", "alpha"), ("t2", "beta"))
        with app.database_runtime.session_local() as session, Session.use(session):
            await Vectors.backfill(TenantNote)
        with app.database_runtime.session_local() as session:
            session.execute(text("delete from embedded_tenant_notes where tenant_id = 't1'"))
            session.commit()

        with app.database_runtime.session_local() as session, Session.use(session):
            result = await Vectors.backfill(TenantNote)

    assert (result.embedded, result.unchanged, result.deleted) == (0, 1, 1)
    assert {row["tenant_id"] for row in _vectors(app, "embedded_tenant_notes__semantic")} == {"t2"}


class NoteUser(BaseModel):
    __tablename__ = "embedded_note_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


_JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")


def _tenant_app(tmp_path: Path) -> Stackemic:
    return Stackemic(
        "embedded-tenants",
        stacks=[TenantNote, Stack(NoteUser)],
        database=SQLite(str(tmp_path / "tenants.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": True, "required": True}},
        plugins=[Auth(AuthConfig(jwt=_JWT, user_model=NoteUser, tenant_claim="tenant"))],
        jobs={},
        vectors=LanceDB(uri=str(tmp_path / "lancedb")),
        embeddings={"semantic": _EMBEDDER},
    )


def _tenant_headers(tenant: str) -> dict[str, str]:
    token = JWTProvider(_JWT).create_access_token({"sub": "1", "tenant": tenant}, token_version=0)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.integration
def test_tenant_writes_reach_their_tenant_through_the_outbox_and_the_job(tmp_path: Path) -> None:
    app = _tenant_app(tmp_path)

    def wait_for(expected: dict[str, str]) -> dict[str, str]:
        found: dict[str, str] = {}
        for _ in range(200):
            found = {
                row["tenant_id"]: row["text"]
                for row in _vectors(app, "embedded_tenant_notes__semantic")
            }
            if found == expected:
                break
            time.sleep(0.05)
        return found

    with TestClient(app.app) as client:
        with app.database_runtime.session_local() as session:
            session.execute(
                text(
                    "insert into embedded_note_users "
                    "(id, is_active, token_version, created_at, updated_at) "
                    "values (1, 1, 0, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
            session.commit()
        for tenant, body in (("t1", "alpha notes"), ("t2", "beta notes")):
            response = client.post(
                _path(app, "add_note"),
                json={"tenant_id": tenant, "body": body},
                headers=_tenant_headers(tenant),
            )
            assert response.status_code == 201, response.text
        indexed = wait_for({"t1": "alpha notes", "t2": "beta notes"})

        removed = client.post(_path(app, "remove_all"), json={}, headers=_tenant_headers("t1"))
        assert removed.status_code == 201, removed.text
        left = wait_for({"t2": "beta notes"})

    assert indexed == {"t1": "alpha notes", "t2": "beta notes"}
    assert left == {"t2": "beta notes"}
