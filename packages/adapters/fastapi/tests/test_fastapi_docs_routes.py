"""The FastAPI adapter publishes no interactive or machine-readable docs routes."""

from __future__ import annotations

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient


class DocsProbe(Stack(BaseModel)):
    __tablename__ = "fastapi_docs_probe"

    @GET("")
    def list(self) -> dict:
        return {"ok": True}


def _app() -> Stackemic:
    return Stackemic(
        "fastapi-docs-routes",
        stacks=[DocsProbe],
        adapters=[FastAPIAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


def test_no_docs_routes_are_published() -> None:
    app = _app()

    with LifespanTestClient(app.app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_canonical_openapi_document_is_still_available_in_process() -> None:
    app = _app()

    document = app.app.openapi()

    assert document["paths"]
