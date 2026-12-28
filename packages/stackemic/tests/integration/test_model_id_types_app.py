"""An app whose base model chooses a UUID id: requests, revisions, and rows agree."""

from __future__ import annotations

import uuid
from pathlib import Path

from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases.migrations.components import render_item
from stackemic.tooling.testing import testing_database_for
from stackemic.tooling.testing.helpers import LifespanTestClient


class UuidAppBase(BaseModel):
    id: uuid.UUID
    owner: str


class UuidNote(Stack(UuidAppBase)):  # type: ignore[misc]
    __tablename__ = "uuid_app_notes"
    __route__ = "uuid-notes"
    title: str
    parent: uuid.UUID | None

    @POST(auth=False)
    def add(self, title: str, parent: uuid.UUID | None = None) -> UuidNote:
        note = UuidNote(title=title, owner="me", parent=parent)
        Session.add(note)
        Session.flush()
        return note

    @GET("one/{note_id}", auth=False)
    def one(self, note_id: uuid.UUID) -> UuidNote:
        return Session.get(UuidNote, note_id)


def test_an_app_reads_and_writes_the_uuid_id_of_its_base(tmp_path: Path) -> None:
    api = Stackemic(
        "uuid-ids",
        stacks=[UuidNote],
        base_model=UuidAppBase,
        database=testing_database_for([UuidNote]),
        mode="dev",
        project_root=tmp_path,
    )
    with LifespanTestClient(api.app) as client:
        first = client.post("/uuid-notes/add", json={"title": "a"})
        assert first.status_code == 201, first.text
        key = first.json()["id"]
        assert str(uuid.UUID(key)) == key
        second = client.post("/uuid-notes/add", json={"title": "b", "parent": key})
        assert second.status_code == 201, second.text
        assert second.json()["parent"] == key
        found = client.get(f"/uuid-notes/one/{key}")
        assert found.json()["title"] == "a"
        assert client.get("/uuid-notes/one/not-a-uuid").status_code == 422


def test_a_revision_of_a_uuid_model_imports_the_public_type() -> None:
    from types import SimpleNamespace

    context = SimpleNamespace(imports=set())
    render_item("type", UuidNote.__table__.c.id.type, context)
    assert context.imports == {"import stackemic.schema"}
