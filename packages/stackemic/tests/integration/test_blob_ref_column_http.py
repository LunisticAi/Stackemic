"""A BlobRefType column is one field: it reads from and writes to HTTP as {"sha256", "size"}."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from stackemic import GET, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.mesh import BlobRef, BlobRefType
from stackemic.schema import Mapped, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

SHA = "a" * 64


class BlobRefDoc(BaseModel):
    __tablename__ = "blob_ref_http_docs"

    title: str = ""
    artifact: Mapped[Optional[BlobRef]] = mapped_column(BlobRefType(), nullable=True)


class BlobRefDocs(Stack(BlobRefDoc)):
    @POST("attach")
    def attach(self, title: str, artifact: Optional[BlobRef] = None):
        row = BlobRefDoc(title=title, artifact=artifact)
        Session.add(row)
        Session.commit()
        return {"id": row.id}

    @GET("by_id/{doc_id}")
    def by_id(self, doc_id: str):
        row = Session.get(BlobRefDoc, doc_id)
        return {"artifact": row.artifact}


def client_for(tmp_path: Path) -> TestClient:
    app = Stackemic(
        "blob-ref-http",
        stacks=[BlobRefDocs],
        database=SQLite(str(tmp_path / "docs.db")),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
    )
    return TestClient(app.app)


def test_a_blob_ref_field_is_stored_and_returned_as_the_same_object(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        created = client.post(
            "/blob_ref_http_docs/attach",
            json={"title": "t", "artifact": {"sha256": SHA, "size": 3}},
        )
        assert created.status_code == 201, created.text
        fetched = client.get(f"/blob_ref_http_docs/by_id/{created.json()['id']}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.json() == {"artifact": {"sha256": SHA, "size": 3}}


def test_an_absent_blob_ref_is_null(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        created = client.post("/blob_ref_http_docs/attach", json={"title": "t"})
        assert created.status_code == 201, created.text
        fetched = client.get(f"/blob_ref_http_docs/by_id/{created.json()['id']}")
        assert fetched.json() == {"artifact": None}


def test_a_malformed_blob_ref_is_refused(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        refused = client.post(
            "/blob_ref_http_docs/attach",
            json={"title": "t", "artifact": {"sha256": "short", "size": 3}},
        )
        assert refused.status_code in (400, 422), refused.text
