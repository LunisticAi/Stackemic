from __future__ import annotations

import pytest

pytest.importorskip("stackemic.adapters.starlette")

import json
import uuid as _uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from sqlalchemy import Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import DELETE, GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.runtime.internal import devtools as runtime_tools_devtools
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

try:
    from pydantic import BaseModel as PydanticModel
except Exception:  # pragma: no cover
    PydanticModel = object  # type: ignore[misc, assignment]


class RunMetadataDetails(TypedDict):
    source: str
    request_id: str


class RunMetadataEnvelope(TypedDict):
    audit: RunMetadataDetails
    labels: dict[str, list[str]]


class ScreenPayload(TypedDict):
    name: str
    title: str
    components: list[dict[str, str]]


class WireframePayload(TypedDict):
    name: str
    screens: list[ScreenPayload]


@dataclass
class RetryPolicy:
    max_attempts: int
    strategy: str


class UnboundedArtifactModel:
    """Custom object intentionally unsupported by canonical typed schema parsing."""


def _stackemic_with_runtime_tools(
    *,
    stacks,
    runtime_tools: str | dict[str, dict[str, object]] | None = "dev",
) -> Stackemic:
    return Stackemic(
        "app",
        stacks=stacks,
        database=testing_database_for(stacks),
        project_root=Path(__file__).resolve().parents[4],
        mode="dev",
        runtime_tools=runtime_tools,
    )


class RuntimeTypedDictCreate(BaseModel):
    __tablename__ = "runtime_typed_dict_create"
    __route__ = "runtime_typed_dict_create"

    id: int

    @POST("")
    def create(self, payload: RunMetadataEnvelope) -> dict[str, bool]:
        return {"ok": True}


class RuntimeTypedDictGet(BaseModel):
    __tablename__ = "runtime_typed_dict_get"
    __route__ = "runtime_typed_dict_get"

    id: int

    @GET("")
    def get(self) -> RunMetadataEnvelope:
        return {
            "audit": {"source": "svc", "request_id": "run"},
            "labels": {"stage": ["inference"]},
        }


class RuntimeWireframeGet(BaseModel):
    __tablename__ = "runtime_wireframe_get"
    __route__ = "runtime_wireframe_get"

    id: int

    @GET("")
    def get(self) -> WireframePayload:
        return {"name": "Home", "screens": []}


class RuntimeDataclassCreate(BaseModel):
    __tablename__ = "runtime_dataclass_create"
    __route__ = "runtime_dataclass_create"

    id: int

    @POST("")
    def create(self, policy: RetryPolicy) -> dict[str, bool]:
        return {"ok": True}


if PydanticModel is not object:

    class PydanticMetadata(PydanticModel):
        run_id: str
        policy: RetryPolicy
        metadata: dict[str, list[str]] | None = None

    class RuntimePydanticCreate(BaseModel):
        __tablename__ = "runtime_pydantic_create"
        __route__ = "runtime_pydantic_create"

        id: int

        @POST("")
        def create(self, payload: PydanticMetadata) -> dict[str, bool]:
            return {"ok": True}


class RuntimeUnsupportedCreate(BaseModel):
    __tablename__ = "runtime_unsupported_create"
    __route__ = "runtime_unsupported_create"

    id: int

    @POST("")
    def create(self, payload: UnboundedArtifactModel) -> dict[str, bool]:
        return {"ok": True}


class EndpointItem(Stack(BaseModel)):
    __tablename__ = "endpoint_items"

    def get(self) -> dict[str, bool]:
        return {"ok": True}


class ScalarCountView(BaseModel):
    __tablename__ = "runtime_scalar_terminal_count"
    __route__ = "runtime_scalar_terminal_count"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))

    @GET("total/{name}")
    def total(self, name) -> int:
        return Session.query(ScalarCountView).filter_by(name=name).count()


class ValidationReplayLocalBinding(BaseModel):
    __tablename__ = "validation_replay_local_binding"
    __route__ = "validation_replay_local_binding"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))

    @POST("")
    def create(self, name) -> ValidationReplayLocalBinding:
        block = ValidationReplayLocalBinding(name=name)
        Session.add(block)
        return block


class ValidationReplayGroupedGet(BaseModel):
    __tablename__ = "validation_replay_grouped_get"
    __route__ = "validation_replay_grouped_get"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))

    @POST("resolve")
    def resolve(self, block_id: int) -> str | None:
        block = Session.get(ValidationReplayGroupedGet, block_id)
        return None if block is None else block.name


class ValidationReplayDeleteByLookup(BaseModel):
    __tablename__ = "validation_replay_delete_by_lookup"
    __route__ = "validation_replay_delete_by_lookup"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))

    def by_id(self, item_id: int) -> ValidationReplayDeleteByLookup | None:
        return Session.get(ValidationReplayDeleteByLookup, item_id)

    @POST("remove")
    def remove(self, item_id: int) -> dict[str, bool]:
        row = ValidationReplayDeleteByLookup.by_id(item_id)
        if row is not None:
            Session.delete(row)
        return {"ok": True}


class ValidationMessageRunById(BaseModel):
    __tablename__ = "validation_message_run_by_id"
    __route__ = "validation_message_run_by_id"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(
        Enum("queued", "running", name="validation_run_status"),
        nullable=False,
    )

    @GET("{message_run_id}")
    def by_id(self, message_run_id: str) -> dict[str, str]:
        row = Session.get(ValidationMessageRunById, message_run_id)
        if row is None:
            raise ValueError("run_not_found")
        return {"id": row.id, "status": row.status}


class ValidationAgents(Stack(BaseModel)):
    __tablename__ = "validation_agents"
    __route__ = "validation_agents"

    def get(self) -> list[dict[str, str]]:
        return [{"id": "agent-1", "name": "default"}]


class NestedCreateArtifactsRecord(BaseModel):
    __tablename__ = "nested_create_artifacts_records"

    id: str
    name: str

    @POST("")
    def create(self, name) -> dict[str, str | None]:
        row = NestedCreateArtifactsRecord(name=name)
        row.id = f"id-{name}"
        Session.add(row)
        try:
            Session.flush()
            Session.commit()
        except Exception:
            pass
        return {"id": getattr(row, "id", None)}


class NestedCreateArtifactsAudit(BaseModel):
    __tablename__ = "nested_create_artifacts_audits"

    id: str
    record_id: str
    note: str

    @POST("")
    def append(self, record_id, note) -> dict[str, str | None]:
        row = NestedCreateArtifactsAudit(record_id=record_id, note=note)
        row.id = f"audit-{record_id}"
        Session.add(row)
        return {"id": getattr(row, "id", None)}


class NestedCreateArtifactsOrchestrator(BaseModel):
    __tablename__ = "nested_create_artifacts_orchestrators"
    __route__ = "nested_create_artifacts_orchestrator"

    id: int

    @POST("quick")
    def quick(self, name: str) -> dict[str, str | None]:
        created = NestedCreateArtifactsRecord.create(name=name)
        record_id = (created or {}).get("id")
        if record_id:
            NestedCreateArtifactsAudit.append(record_id=record_id, note=name)
        try:
            Session.flush()
        except Exception:
            pass
        return created


class RuntimeSerializationBlock(BaseModel):
    __tablename__ = "runtime_serialization_blocks"
    __route__ = "runtime_serialization_blocks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    message_run_id: Mapped[str] = mapped_column(String(64))
    sequence_order: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(String(255))

    @GET("list_for_run/{message_run_id}")
    def list_for_run(
        self,
        message_run_id,
        limit: int = 500,
    ) -> list[dict[str, object]]:
        q = (
            Session.query(RuntimeSerializationBlock)
            .filter(RuntimeSerializationBlock.message_run_id == message_run_id)
            .order_by(RuntimeSerializationBlock.sequence_order.asc())
        )
        if isinstance(limit, int) and limit > 0:
            q = q.limit(limit)
        rows = q.all()
        result = []
        for row in rows:
            data = {}
            try:
                data = row.to_json()
            except Exception:
                try:
                    data = row.__dict__.copy()
                    data.pop("_sa_instance_state", None)
                except Exception:
                    data = {}
            result.append(data)
        return result


class RuntimeOpsReadOnly(BaseModel):
    __tablename__ = "runtime_ops_readonly"
    __route__ = "runtime_ops_readonly"

    id: int
    name: str

    @GET("by-name/{name}")
    def by_name(self, name) -> list[RuntimeOpsReadOnly]:
        return Session.query(RuntimeOpsReadOnly).filter_by(name=name).all()


class RuntimeOpsMutating(BaseModel):
    __tablename__ = "runtime_ops_mutating"
    __route__ = "runtime_ops_mutating"

    id: int
    name: str

    @POST("")
    def create(self, name) -> dict[str, object]:
        row = RuntimeOpsMutating(name=name)
        Session.add(row)
        Session.flush()
        Session.commit()
        return {"id": getattr(row, "id", None)}


class RuntimeOpsNoSession(Stack(BaseModel)):
    __tablename__ = "runtime_ops_no_session"
    __route__ = "runtime_ops_no_session"

    @GET("")
    def list(self) -> dict[str, bool]:
        return {"ok": True}


class RuntimeOpsImplicitCommit(BaseModel):
    __tablename__ = "runtime_ops_implicit_commit"
    __route__ = "runtime_ops_implicit_commit"

    id: int
    name: str

    @DELETE("{item_id}")
    def remove(self, item_id: int) -> dict[str, bool]:
        row = Session.get(RuntimeOpsImplicitCommit, item_id)
        if row is not None:
            Session.delete(row)
        return {"ok": True}


class ExportTask(Stack(BaseModel)):
    __tablename__ = "runtime_export_tasks"

    title: str

    @GET("count")
    def count(self) -> dict[str, int]:
        return {"count": 0}


class ExportNote(BaseModel):
    __tablename__ = "runtime_export_notes"
    __route__ = "runtime_export_notes"

    body: str

    @GET("latest")
    def latest(self) -> dict[str, str]:
        return {"body": ""}


class ExportProject(BaseModel):
    __tablename__ = "runtime_export_projects"

    title: str


class ExportBoard(BaseModel):
    __tablename__ = "runtime_export_boards"

    title: str

    @GET("headline")
    def headline(self) -> dict[str, str]:
        return {"title": ""}


class ExportBoards(Stack(ExportBoard)):
    __route__ = "runtime_export_board_surface"


class ExportRevision(BaseModel):
    __tablename__ = "runtime_export_revisions"

    number: int


class ExportComment(BaseModel):
    __tablename__ = "runtime_export_comments"
    __route__ = "runtime_export_comments"

    body: str

    @GET("recent")
    def recent(self) -> dict[str, str]:
        return {"body": ""}


class ExportHealth(BaseModel):
    __route__ = "runtime_export_health"

    @GET("ping")
    def ping(self) -> str:
        return "pong"


class ExportStatus(BaseModel):
    __route__ = "runtime_export_status"

    @GET("ping")
    def ping(self) -> str:
        return "pong"


class ExportProjects(Stack(ExportProject, ExportRevision, ExportComment)):
    __route__ = "runtime_export_project_surface"

    @GET("summary")
    def summary(self) -> dict[str, str]:
        return {"title": ""}


class ExportProjectAdmin(Stack(ExportProject)):
    __route__ = "runtime_export_project_admin"

    @GET("audit")
    def audit(self) -> dict[str, str]:
        return {"title": ""}


def test_runtime_artifacts_export_one_client_stack_per_registered_stack(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    app = _stackemic_with_runtime_tools(
        stacks=[
            ExportTask,
            Stack(ExportNote),
            ExportProjects,
            ExportProjectAdmin,
            ExportBoards,
            Stack(ExportHealth),
            Stack(ExportStatus),
        ]
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")
        view = client.get("/_stackemic/devtools/view")

    assert response.status_code == 200
    payload = response.json()
    assert view.status_code == 200, view.json()
    assert {endpoint["stack_id"] for endpoint in view.json()["endpoints"].values()} <= set(
        view.json()["stacks"]
    )

    def model_id(model: type) -> str:
        return f"{model.__module__}:{model.__name__}"

    assert payload["exports"] == {
        "ExportTaskStack": model_id(ExportTask),
        "ExportNoteStack": model_id(ExportNote),
        "ExportProjectsStack": model_id(ExportProjects),
        "ExportProjectAdminStack": model_id(ExportProjectAdmin),
        "ExportBoardsStack": model_id(ExportBoards),
        "ExportCommentStack": model_id(ExportComment),
        "ExportHealthStack": model_id(ExportHealth),
        "ExportStatusStack": model_id(ExportStatus),
    }
    assert set(payload["stacks"]) == set(payload["exports"].values())
    identities = {
        stack_id: (
            stack["export_name"],
            stack["primary_model_id"],
            stack["model_ids"],
            sorted(stack["methods"]),
        )
        for stack_id, stack in payload["stacks"].items()
    }
    assert identities == {
        model_id(ExportTask): (
            "ExportTaskStack",
            model_id(ExportTask),
            [model_id(ExportTask)],
            ["count"],
        ),
        model_id(ExportNote): (
            "ExportNoteStack",
            model_id(ExportNote),
            [model_id(ExportNote)],
            ["latest"],
        ),
        model_id(ExportProjects): (
            "ExportProjectsStack",
            model_id(ExportProject),
            sorted([model_id(ExportProject), model_id(ExportRevision), model_id(ExportComment)]),
            ["recent", "summary"],
        ),
        model_id(ExportProjectAdmin): (
            "ExportProjectAdminStack",
            model_id(ExportProject),
            [model_id(ExportProject)],
            ["audit"],
        ),
        model_id(ExportBoards): (
            "ExportBoardsStack",
            model_id(ExportBoard),
            [model_id(ExportBoard)],
            ["headline"],
        ),
        model_id(ExportComment): (
            "ExportCommentStack",
            model_id(ExportComment),
            [model_id(ExportComment)],
            ["recent"],
        ),
        model_id(ExportHealth): (
            "ExportHealthStack",
            model_id(ExportHealth),
            [model_id(ExportHealth)],
            ["ping"],
        ),
        model_id(ExportStatus): (
            "ExportStatusStack",
            model_id(ExportStatus),
            [model_id(ExportStatus)],
            ["ping"],
        ),
    }


def test_runtime_artifacts_endpoint_default_contract(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[EndpointItem],
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
    )
    assert not (tmp_path / "stackemic.project.json").exists()

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 404

    response = client.get("/_stackemic/artifacts?fresh=1")

    assert response.status_code == 404

    app = _stackemic_with_runtime_tools(stacks=[EndpointItem])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == 3
    assert isinstance(payload.get("generated_at"), str)
    assert payload.get("base_url") == ""
    assert isinstance(payload.get("endpoints"), dict)
    assert isinstance(payload.get("stacks"), dict)
    assert isinstance(payload.get("exports"), dict)
    assert isinstance(payload.get("models"), dict)
    assert isinstance(payload.get("schemas"), dict)
    assert isinstance(payload.get("etag"), str)


def test_artifacts_route_serves_named_client(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[EndpointItem])
    app.clients.client("browser", endpoints=[])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        default = client.get("/_stackemic/artifacts")
        named = client.get("/_stackemic/artifacts?client=browser")

    assert default.status_code == 200
    assert named.status_code == 200
    assert default.json()["endpoints"]
    assert named.json()["endpoints"] == {}
    assert named.json()["etag"] != default.json()["etag"]


def test_artifacts_route_unknown_client_is_404(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[EndpointItem])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts?client=missing")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "client_not_defined"


def test_runtime_artifacts_endpoint_supports_etag_conditional_get(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[EndpointItem])
    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        first = client.get("/_stackemic/artifacts")
        assert first.status_code == 200
        etag = first.headers.get("etag")
        assert isinstance(etag, str) and etag
        second = client.get("/_stackemic/artifacts", headers={"If-None-Match": etag})
        assert second.status_code == 304


def test_runtime_artifacts_endpoint_includes_docstring_fallback_docs(
    tmp_path: Path,
    monkeypatch,
):
    class RuntimeDocumentedModel(BaseModel):
        """Runtime model docs.

        Runtime model description for endpoint contract assertions.
        """

        __tablename__ = "runtime_artifacts_documented_models"
        id: int

        @GET("item/{item_id}")
        def by_id(self, item_id: int) -> dict[str, int]:
            """Get one documented item."""
            return {"id": item_id}

    RuntimeStackBase = Stack(RuntimeDocumentedModel)

    class RuntimeDocumentedStack(RuntimeStackBase):
        """Runtime stack docs.

        Stack-level fallback docs for the runtime contract.
        """

        @POST("create")
        def create_item(self, item_id: int):
            return {"id": item_id}

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[RuntimeDocumentedStack])
    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()

    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_artifacts_documented_models/item/{item_id}"
            and item["method"] == "GET"
        ),
        None,
    )
    assert endpoint is not None
    assert endpoint["summary"] == "Get one documented item."
    assert endpoint["description"] == ""

    assert payload["models"], payload["models"]
    assert payload["stacks"], payload["stacks"]

    model_entry = next(
        (
            entry
            for entry in payload["models"].values()
            if entry.get("summary") == "Runtime model docs."
        ),
        None,
    )
    stack_entry = next(
        (
            entry
            for entry in payload["stacks"].values()
            if entry.get("summary") == "Runtime stack docs."
        ),
        None,
    )
    assert model_entry is not None
    assert stack_entry is not None

    assert model_entry["summary"] == "Runtime model docs."
    assert (
        model_entry["description"] == "Runtime model description for endpoint contract assertions."
    )
    assert stack_entry["summary"] == "Runtime stack docs."
    assert stack_entry["description"] == "Stack-level fallback docs for the runtime contract."


def test_stack_catalog_uses_captured_graph_docs_and_keeps_explicit_empty():
    from stackemic.runtime.codegen.artifacts.client_generation.export.catalog_build import (
        build_stack_catalog,
    )

    class Model(BaseModel):
        """Model summary."""

        __tablename__ = "stack_catalog_graph_docs"
        id: int

    class Root(Stack(Model)):
        """Root summary.

        Root details.
        """

    class Empty(Stack(Model)):
        """Ignored root text."""

        __docs__ = ""

    assert next(iter(Root.get_config().stacks.values())).doc["summary"] == "Root summary."
    Root.__doc__ = "Changed after graph capture."
    root_entry = next(iter(build_stack_catalog(None, [Root]).values()))
    empty_entry = next(iter(build_stack_catalog(None, [Empty]).values()))
    assert (root_entry["summary"], root_entry["description"]) == ("Root summary.", "Root details.")
    assert (empty_entry["summary"], empty_entry["description"]) == ("", "")


def test_runtime_artifacts_endpoint_exposes_crud_schemas(tmp_path: Path, monkeypatch):
    from stackemic import POST

    class ItemModel(BaseModel):
        __tablename__ = "crud_schema_items"
        __route__ = "items"
        id: int

        @POST("")
        def create(self, payload: dict) -> dict:
            return payload

        def get(self) -> list[dict[str, int]]:
            return [{"id": 1}]

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(ItemModel)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    assert payload.get("schemas")
    create_endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/items" and item["method"] == "POST"
        ),
        None,
    )
    list_endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/items" and item["method"] == "GET"
        ),
        None,
    )
    assert create_endpoint is not None
    assert list_endpoint is not None
    assert create_endpoint["request_schema"] is not None
    assert create_endpoint["response_schema"] is not None
    assert list_endpoint["response_schema"] is not None


def test_runtime_artifacts_endpoint_resolves_stack_backed_model_returns(
    tmp_path: Path, monkeypatch
):
    class Item(Stack(BaseModel)):
        __tablename__ = "runtime_registered_model_returns"

        name: Mapped[str] = mapped_column(String, nullable=False)

        @GET("/{id}")
        def get(self, id) -> Item:
            return Session.get(Item, id)

        @GET("")
        def list(self) -> list[Item]:
            return Session.query(Item).all()

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Item])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    assert payload["schemas"]["Item"]["properties"]["name"] == {"type": "string"}
    get_endpoint = next(
        endpoint
        for endpoint in payload["endpoints"].values()
        if endpoint["path"].endswith("/{id}") and endpoint["method"] == "GET"
    )
    list_endpoint = next(
        endpoint
        for endpoint in payload["endpoints"].values()
        if endpoint["path"].endswith("runtime_registered_model_returns")
        and endpoint["method"] == "GET"
    )
    assert get_endpoint["response_schema"] == {"$ref": "#/components/schemas/Item"}
    assert list_endpoint["response_schema"] == {
        "type": "array",
        "items": {"$ref": "#/components/schemas/Item"},
    }
    assert "x-stackemic-unsupported-annotation" not in json.dumps(payload)


def test_runtime_artifacts_endpoint_keeps_query_params_out_of_body_schema(
    tmp_path: Path, monkeypatch
):
    class SearchModel(Stack(BaseModel)):
        __tablename__ = "search_items"
        __route__ = "search"

        @GET("items")
        def items(
            self,
            query: str,
            include_archived: str = "false",
        ) -> dict[str, str]:
            return {"query": query, "include_archived": include_archived}

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[SearchModel])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/search/items" and item["method"] == "GET"
        ),
        None,
    )
    assert endpoint is not None
    assert endpoint["request_schema"] is None
    stack_method = next(
        stack["methods"]["items"]
        for stack in payload["stacks"].values()
        if "items" in stack["methods"]
    )
    request_schema = stack_method["request_schema"]
    assert isinstance(request_schema, dict)
    props = request_schema.get("properties", {})
    assert "query" in props
    assert "include_archived" in props


def test_runtime_artifacts_endpoint_preserves_nested_typed_dict_request_schema(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    stacks = [
        Stack(RuntimeTypedDictCreate),
        Stack(RuntimeTypedDictGet),
        Stack(RuntimeDataclassCreate),
        Stack(RuntimeUnsupportedCreate),
    ]
    if PydanticModel is not object:
        stacks.append(Stack(RuntimePydanticCreate))
    app = _stackemic_with_runtime_tools(stacks=stacks)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_typed_dict_create" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    request_schema = endpoint["request_schema"]
    assert isinstance(request_schema, dict)
    metadata = request_schema.get("properties", {}).get("payload")
    assert isinstance(metadata, dict)
    assert metadata.get("type") == "object"
    assert metadata.get("required") == ["audit", "labels"]
    properties = metadata.get("properties", {})
    assert properties == {
        "audit": {
            "type": "object",
            "properties": {"source": {"type": "string"}, "request_id": {"type": "string"}},
            "required": ["source", "request_id"],
        },
        "labels": {
            "type": "object",
            "additionalProperties": {"type": "array", "items": {"type": "string"}},
        },
    }


def test_runtime_artifacts_endpoint_preserves_nested_typed_dict_response_schema(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    app = _stackemic_with_runtime_tools(stacks=[Stack(RuntimeTypedDictGet)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_typed_dict_get" and item["method"] == "GET"
        ),
        None,
    )
    assert endpoint is not None
    schema = endpoint["response_schema"]
    assert isinstance(schema, dict)
    assert schema.get("type") == "object"
    assert schema.get("required") == ["audit", "labels"]
    properties = schema.get("properties", {})
    assert properties["audit"] == {
        "type": "object",
        "properties": {"source": {"type": "string"}, "request_id": {"type": "string"}},
        "required": ["source", "request_id"],
    }
    assert properties["labels"] == {
        "type": "object",
        "additionalProperties": {"type": "array", "items": {"type": "string"}},
    }


def test_runtime_artifacts_endpoint_preserves_nested_typed_dict_title_property(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    app = _stackemic_with_runtime_tools(stacks=[Stack(RuntimeWireframeGet)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        item
        for item in payload["endpoints"].values()
        if item["path"] == "/runtime_wireframe_get" and item["method"] == "GET"
    )
    screen_schema = endpoint["response_schema"]["properties"]["screens"]["items"]

    assert screen_schema["properties"]["title"] == {"type": "string"}
    assert screen_schema["required"] == ["name", "title", "components"]
    assert set(screen_schema["required"]) <= set(screen_schema["properties"])


def test_runtime_artifacts_endpoint_preserves_nested_dataclass_request_schema(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    app = _stackemic_with_runtime_tools(stacks=[Stack(RuntimeDataclassCreate)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_dataclass_create" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    request_schema = endpoint["request_schema"]
    assert isinstance(request_schema, dict)
    policy = request_schema.get("properties", {}).get("policy")
    assert policy == {
        "type": "object",
        "properties": {
            "max_attempts": {"type": "integer"},
            "strategy": {"type": "string"},
        },
        "required": ["max_attempts", "strategy"],
    }


def test_runtime_artifacts_endpoint_preserves_nested_pydantic_request_schema(
    tmp_path: Path, monkeypatch
):
    if PydanticModel is object:
        pytest.skip("Pydantic not installed")

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    app = _stackemic_with_runtime_tools(stacks=[Stack(RuntimePydanticCreate)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_pydantic_create" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    request_schema = endpoint["request_schema"]
    assert isinstance(request_schema, dict)
    properties = request_schema.get("properties", {}).get("payload", {}).get("properties", {})
    assert properties["run_id"] == {"type": "string"}
    assert properties["policy"] == {
        "type": "object",
        "properties": {
            "max_attempts": {"type": "integer"},
            "strategy": {"type": "string"},
        },
        "required": ["max_attempts", "strategy"],
    }


def test_runtime_artifacts_endpoint_flags_unsupported_payload_schema(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)
    app = _stackemic_with_runtime_tools(stacks=[Stack(RuntimeUnsupportedCreate)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_unsupported_create" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    request_schema = endpoint["request_schema"]
    payload_schema = request_schema.get("properties", {}).get("payload")
    assert isinstance(payload_schema, dict)
    assert payload_schema.get("type") == "object"
    assert payload_schema.get("x-stackemic-unsupported-annotation") is not None


def test_runtime_artifacts_endpoint_preserves_typed_mapping_request_schema(
    tmp_path: Path, monkeypatch
):
    class RunMetadataModel(BaseModel):
        __tablename__ = "typed_run_metadata"
        __route__ = "typed_run_metadata"

        id: int
        run_metadata: dict[str, str] | None

        @POST("")
        def create(self, run_metadata=None) -> dict[str, bool]:
            return {"ok": True}

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(RunMetadataModel)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/typed_run_metadata" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    request_schema = endpoint["request_schema"]
    assert isinstance(request_schema, dict)
    run_metadata = request_schema.get("properties", {}).get("run_metadata")
    assert isinstance(run_metadata, dict)
    assert run_metadata == {
        "anyOf": [
            {
                "additionalProperties": {"type": "string"},
                "type": "object",
            },
            {"type": "null"},
        ],
        "default": None,
    }


def test_runtime_artifacts_endpoint_preserves_typed_dict_response_schema(
    tmp_path: Path, monkeypatch
):
    class AgentsModel(Stack(BaseModel)):
        __tablename__ = "agents"
        __route__ = "agents"

        def get(self) -> dict[str, list[str]]:
            return {"agents": []}

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[AgentsModel])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/agents" and item["method"] == "GET"
        ),
        None,
    )
    assert endpoint is not None
    schema = endpoint["response_schema"]
    assert schema is not None
    assert schema.get("type") == "object"
    assert schema.get("additionalProperties") == {
        "type": "array",
        "items": {"type": "string"},
    }


def test_runtime_artifacts_endpoint_returns_503_when_runtime_cache_disabled(
    tmp_path: Path, monkeypatch
):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "1")
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[EndpointItem])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail.get("error") == "artifacts_unavailable"


def test_runtime_artifacts_endpoint_fresh_query_forces_runtime_refresh(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[EndpointItem])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        baseline_response = client.get("/_stackemic/artifacts")
    assert baseline_response.status_code == 200
    baseline = baseline_response.json()

    artifact_path = (
        cache_root / "projects" / app.runtime_project_ref.key / "stackemic.artifacts.json"
    )
    stale = dict(baseline)
    stale["generated_at"] = "stale-marker"
    artifact_path.write_text(json.dumps(stale), encoding="utf-8")

    refreshed = dict(baseline)
    refreshed["generated_at"] = "fresh-marker"
    calls = {"count": 0}

    def _stub_refresh(_instance) -> None:
        calls["count"] += 1
        artifact_path.write_text(json.dumps(refreshed), encoding="utf-8")

    monkeypatch.setattr(runtime_tools_devtools, "refresh_runtime_artifacts", _stub_refresh)

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts?fresh=1")

    assert response.status_code == 200
    payload = response.json()
    assert calls["count"] == 1
    assert payload["generated_at"] == "fresh-marker"


def test_runtime_artifacts_scalar_terminal_route_exports_validation_payload(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(ScalarCountView)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_scalar_terminal_count/total/{name}"
            and item["method"] == "GET"
        ),
        None,
    )
    assert endpoint is not None
    for legacy_key in (
        "active",
        "inactive_error_code",
        "inactive_reason_codes",
        "inactive_reason_details",
        "validation",
    ):
        assert legacy_key not in endpoint


def test_runtime_artifacts_list_for_run_serialization_has_no_query_row_attr_blockers(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(RuntimeSerializationBlock)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/runtime_serialization_blocks/list_for_run/{message_run_id}"
            and item["method"] == "GET"
        ),
        None,
    )
    assert endpoint is not None
    assert "inactive_reason_codes" not in endpoint


def test_runtime_artifacts_local_binding_route_validation_is_non_failing(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(ValidationReplayLocalBinding)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/validation_replay_local_binding" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    assert "active" not in endpoint
    assert "validation" not in endpoint


def test_runtime_artifacts_grouped_session_get_route_validation_is_non_failing(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(ValidationReplayGroupedGet)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/validation_replay_grouped_get/resolve" and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    assert "active" not in endpoint
    assert "validation" not in endpoint


def test_runtime_artifacts_call_result_delete_route_avoids_unmapped_instance_error(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[Stack(ValidationReplayDeleteByLookup)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/validation_replay_delete_by_lookup/remove"
            and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    assert "active" not in endpoint
    assert "validation" not in endpoint


def test_runtime_artifacts_nested_orchestrator_route_avoids_checkpoint_ambiguity(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[
            Stack(NestedCreateArtifactsRecord),
            Stack(NestedCreateArtifactsAudit),
            Stack(NestedCreateArtifactsOrchestrator),
        ],
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/nested_create_artifacts_orchestrator/quick"
            and item["method"] == "POST"
        ),
        None,
    )
    assert endpoint is not None
    assert "active" not in endpoint
    assert "inactive_reason_codes" not in endpoint
    assert "validation" not in endpoint


def test_runtime_artifacts_agents_and_message_run_routes_have_no_lookuperror_or_replay_binding_failures(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(stacks=[ValidationAgents, Stack(ValidationMessageRunById)])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    agents = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/validation_agents" and item["method"] == "GET"
        ),
        None,
    )
    by_id = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["path"] == "/validation_message_run_by_id/{message_run_id}"
            and item["method"] == "GET"
        ),
        None,
    )
    assert agents is not None
    assert by_id is not None

    for endpoint in (agents, by_id):
        assert "active" not in endpoint
        assert "inactive_error_code" not in endpoint
        assert "inactive_reason_codes" not in endpoint
        assert "validation" not in endpoint


def test_runtime_artifacts_includes_constructor_and_blocker_payload_details(
    tmp_path: Path, monkeypatch
):
    class UuidConstructorArtifact(BaseModel):
        __tablename__ = "uuid_constructor_artifacts"

        id: Mapped[str] = mapped_column(String(64), primary_key=True)
        name: Mapped[str] = mapped_column(String(255))

        @POST("")
        def create(self, name) -> dict[str, str]:
            row = UuidConstructorArtifact(id=_uuid.uuid4().hex, name=name)
            Session.add(row)
            return {"id": row.id}

    class QueryRowArtifact(BaseModel):
        __tablename__ = "query_row_artifacts"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        session_id: Mapped[str] = mapped_column(String(255))

        @GET("session/{session_id}")
        def query_session(self, session_id) -> list[object]:
            rows = (
                Session.query(QueryRowArtifact)
                .filter(QueryRowArtifact.session_id == session_id)
                .all()
            )
            for row in rows:
                Session.query(QueryRowArtifact).filter(QueryRowArtifact.id == row.id).all()
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[Stack(UuidConstructorArtifact), Stack(QueryRowArtifact)]
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    active_endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["method"] == "POST" and item["path"] == "/uuid_constructor_artifacts"
        ),
        None,
    )
    assert active_endpoint is not None
    assert "active" not in active_endpoint
    assert "inactive_reason_codes" not in active_endpoint

    inactive_endpoint = next(
        (
            item
            for item in payload["endpoints"].values()
            if item["method"] == "GET"
            and item["path"] == "/query_row_artifacts/session/{session_id}"
        ),
        None,
    )
    assert inactive_endpoint is not None
    assert "active" not in inactive_endpoint
    assert "inactive_reason_codes" not in inactive_endpoint


def test_runtime_artifacts_database_operations_covers_readonly_mutating_and_empty(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = _stackemic_with_runtime_tools(
        stacks=[
            Stack(RuntimeOpsReadOnly),
            Stack(RuntimeOpsMutating),
            RuntimeOpsNoSession,
            Stack(RuntimeOpsImplicitCommit),
        ],
    )

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get("/_stackemic/devtools/view?fresh=true")

    assert response.status_code == 200
    endpoints = response.json()["endpoints"]

    readonly_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "GET" and item["path"] == "/runtime_ops_readonly/by-name/{name}"
    )
    assert "database_operations" not in readonly_endpoint

    mutating_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "POST" and item["path"] == "/runtime_ops_mutating"
    )
    assert "database_operations" not in mutating_endpoint

    no_session_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "GET" and item["path"] == "/runtime_ops_no_session"
    )
    assert "database_operations" not in no_session_endpoint

    implicit_commit_endpoint = next(
        item
        for item in endpoints.values()
        if item["method"] == "DELETE" and item["path"] == "/runtime_ops_implicit_commit/{item_id}"
    )
    assert "database_operations" not in implicit_commit_endpoint
