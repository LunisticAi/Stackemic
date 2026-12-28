"""The forms that an endpoint can use to declare an upload."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import Field
from stackemic import POST, BaseModel, Stack, Stackemic, UploadFile
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient
from typer.testing import CliRunner
from typing_extensions import TypeAliasType

FILE = ("a.txt", b"hi")


class Upload(BaseModel):
    __tablename__ = "uploads"

    name: str


Document = TypeAliasType("Document", UploadFile)


class Uploads(Stack(Upload)):
    @POST(auth=False)
    def named(self, file: Document) -> str:
        return file.filename

    @POST(auth=False)
    def described(self, file: Annotated[UploadFile, Field(description="A text file")]) -> str:
        return file.filename

    @POST(auth=False)
    def optional(self, title: str = "", file: UploadFile | None = None) -> str:
        return title + (file.filename if file else "none")

    @POST(auth=False)
    def limited(self, files: Annotated[list[UploadFile], Field(max_length=2)]) -> int:
        return len(files)

    @POST(auth=False)
    def optional_list(self, files: list[UploadFile] | None = None) -> int:
        return len(files or [])


@pytest.fixture(params=[StarletteAdapter, FastAPIAdapter])
def client(request: pytest.FixtureRequest, tmp_path: Path):
    app = Stackemic(
        "uploads",
        stacks=[Uploads],
        adapters=[request.param()],
        database=SQLite(str(tmp_path / "uploads.db")),
        mode="dev",
        project_root=tmp_path,
    )
    with LifespanTestClient(app.app) as client:
        yield client


def test_an_upload_can_be_annotated_and_optional(client) -> None:
    assert client.post("/uploads/described", files={"file": FILE}).json() == "a.txt"
    assert client.post("/uploads/named", files={"file": FILE}).json() == "a.txt"
    assert client.post("/uploads/optional").json() == "none"
    sent = client.post("/uploads/optional", files={"file": FILE}, data={"title": "T-"})
    assert sent.json() == "T-a.txt"


def test_an_upload_list_can_have_a_limit_and_be_optional(client) -> None:
    def send(name: str, count: int):
        return client.post(f"/uploads/{name}", files=[("files", FILE)] * count)

    assert send("limited", 2).json() == 2
    refused = send("limited", 3)
    assert refused.status_code == 422
    assert refused.json()["detail"]["details"]["errors"][0]["code"] == "too_long"
    assert [send("optional_list", count).json() for count in (1, 2)] == [1, 2]
    assert client.post("/uploads/optional_list").json() == 0


def _application(tmp_path: Path, *adapters: Any) -> Stackemic:
    return Stackemic(
        "upload-interfaces",
        stacks=[Uploads],
        adapters=[StarletteAdapter(), *adapters],
        database=SQLite(str(tmp_path / "uploads.db")),
        mode="dev",
        project_root=tmp_path,
    )


def test_openapi_declares_a_form_for_an_upload(tmp_path: Path) -> None:
    with LifespanTestClient(_application(tmp_path, SwaggerAdapter()).app) as client:
        paths = client.get("/_stackemic/swagger/openapi.json").json()["paths"]
    for name in ("named", "described", "optional", "limited", "optional_list"):
        content = paths[f"/uploads/{name}"]["post"]["requestBody"]["content"]
        assert list(content) == ["multipart/form-data"], name


@pytest.mark.parametrize("interface", ["mcp", "cli"])
def test_only_an_http_form_can_send_a_required_upload(tmp_path: Path, interface: str) -> None:
    application = _application(tmp_path, FastMCPAdapter(), TyperAdapter())
    publish = {"mcp": application.fastmcp.server, "cli": application.typer.application}[interface]

    with pytest.raises(ValueError, match="argument 'file' is a file upload") as refused:
        publish(endpoints=["Uploads.named"], access="public")

    assert """extend={'Uploads.named': {"enabled": False}}""" in str(refused.value)


async def test_the_named_remedy_keeps_the_other_endpoints(tmp_path: Path) -> None:
    application = _application(tmp_path, FastMCPAdapter(), TyperAdapter())
    without_files = {
        f"Uploads.{name}": {"enabled": False} for name in ("named", "described", "limited")
    }

    server = application.fastmcp.server(extend=without_files, access="public")
    command = application.typer.application(extend=without_files, access="public")

    tools = {tool.name for tool in await server.list_tools()}
    assert tools == {"uploads_optional", "uploads_optional_list"}
    shown = CliRunner().invoke(command, ["uploads", "--help"]).output
    assert "optional" in shown and "named" not in shown


def test_webmcp_leaves_out_an_endpoint_with_a_required_upload(tmp_path: Path) -> None:
    application = _application(tmp_path, WebMCPAdapter())
    application.webmcp.surface(endpoints=["Uploads.*"])

    with LifespanTestClient(application.app) as client:
        payload = client.get("/_stackemic/artifacts").json()

    surfaces = payload.get("artifacts", payload)["client_surfaces"]["webmcp"]["surfaces"]
    names = {tool["name"] for surface in surfaces.values() for tool in surface["tools"]}
    assert names == {"Uploads.optional", "Uploads.optional_list"}


async def test_an_optional_upload_is_not_an_argument_of_a_tool_or_command(tmp_path: Path) -> None:
    application = _application(tmp_path, FastMCPAdapter(), TyperAdapter())
    server = application.fastmcp.server(endpoints=["Uploads.optional"], access="public")
    command = application.typer.application(endpoints=["Uploads.optional"], access="public")

    (tool,) = await server.list_tools()

    assert list(tool.parameters["properties"]) == ["title"]
    shown = CliRunner().invoke(command, ["uploads", "optional", "--help"]).output
    assert "--title" in shown and "--file" not in shown
