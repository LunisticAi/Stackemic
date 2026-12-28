from __future__ import annotations

from typing import Annotated

import pytest
from pydantic import BaseModel as RequestModel
from sqlalchemy import Boolean, Integer
from stackemic import GET, POST, BaseModel, Constellation, Stack
from stackemic.core.contracts.typing import endpoint_type_info
from stackemic.core.stacks.hybrid import Hybrid as compose_hybrid
from stackemic.runtime.codegen.artifacts.client_generation.export.openapi_build import (
    build_openapi,
)
from stackemic.schema import JSON, Mapped, String, mapped_column


def _route(stack: type, method_name: str):
    return next(route for route in stack.get_config().routes if route.method_name == method_name)


def _endpoint_type_info(stack: type, method_name: str):
    """Resolve type info through the central resolver with the registered handler."""
    method = stack.get_http_methods()[method_name]["original_method"]
    return endpoint_type_info(stack, method)


class _DescribedMetadata:
    """Supported ``Annotated`` metadata carrying a description attribute."""

    def __init__(self, description: str) -> None:
        self.description = description


def test_hybrid_root_owns_its_documentation_not_its_models() -> None:
    class Primary(BaseModel):
        """Primary model docs."""

        __tablename__ = "hybrid_root_doc_primary"
        id: int

    class Secondary(BaseModel):
        """Secondary model docs."""

        __tablename__ = "hybrid_root_doc_secondary"
        id: int

    class First(Stack(Primary)):
        """First Stack docs."""

    class Second(Stack(Secondary)):
        """Second Stack docs."""

    class Tracker(compose_hybrid(First, Second)):
        """Tracker root docs.

        Root-only details.
        """

    graph = Tracker.get_config()
    root = graph.stacks[f"{Tracker._stack_scope_id}:Tracker"]
    assert root.doc == {"summary": "Tracker root docs.", "description": "Root-only details."}
    assert root.primary == "Primary"
    assert graph.stacks[next(iter(First.get_config().stacks))].doc["summary"] == "First Stack docs."


def test_hybrid_endpoint_infers_primary_and_additional_model_fields() -> None:
    class KnowledgeBase(BaseModel):
        __tablename__ = "hybrid_field_knowledge_bases"

        kb_id: str

    class KnowledgeChunk(BaseModel):
        __tablename__ = "hybrid_field_knowledge_chunks"

        chunk_index: int

    class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
        @GET("{kb_id}")
        def by_id(self, kb_id):
            return {"kb_id": kb_id}

        @GET("{kb_id}/chunks/{chunk_index}")
        def chunk(self, kb_id, chunk_index):
            return {"kb_id": kb_id, "chunk_index": chunk_index}

    by_id = _route(KnowledgeBases, "by_id")
    chunk = _route(KnowledgeBases, "chunk")

    assert by_id.type_info.parameters["kb_id"] is str
    assert chunk.type_info.parameters == {"kb_id": str, "chunk_index": int}


def test_hybrid_endpoint_keeps_typed_derived_parameter_external() -> None:
    class KnowledgeBase(BaseModel):
        __tablename__ = "hybrid_external_knowledge_bases"

        kb_id: str

    class KnowledgeChunk(BaseModel):
        __tablename__ = "hybrid_external_knowledge_chunks"

        chunk_index: int

    class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
        @GET("search")
        def search(self, limit: int = 10):
            return {"limit": limit}

    route = _route(KnowledgeBases, "search")

    assert route.type_info.parameters["limit"] is int


def test_hybrid_field_name_collision_uses_primary_model_type() -> None:
    class KnowledgeBase(BaseModel):
        __tablename__ = "hybrid_collision_primary"

        kb_id: str

    class PluginInstance(BaseModel):
        __tablename__ = "hybrid_collision_secondary"

        kb_id: str | None

    class KnowledgeBases(Stack(KnowledgeBase, PluginInstance)):
        @GET("{kb_id}")
        def lookup(self, kb_id):
            return {"kb_id": kb_id}

    route = _route(KnowledgeBases, "lookup")

    assert route.type_info.parameters["kb_id"] is str


def test_consumer_hybrid_keeps_primary_request_type_and_model_storage_nullability() -> None:
    class ApiKey(BaseModel):
        __tablename__ = "consumer_hybrid_api_keys"

        key_id: str

    class Call(BaseModel):
        __tablename__ = "consumer_hybrid_calls"

        key_id: str | None

    class Event(BaseModel):
        __tablename__ = "consumer_hybrid_events"

        key_id: str | None

    class Calls(Stack(ApiKey, Call, Event)):
        @GET("{key_id}")
        def by_key(self, key_id) -> dict[str, str]:
            return {"key_id": key_id}

    route = _route(Calls, "by_key")

    assert route.type_info.parameters["key_id"] is str
    assert route.type_info.return_type == dict[str, str]
    assert ApiKey.__table__.c.key_id.nullable is False
    assert Call.__table__.c.key_id.nullable is True
    assert Event.__table__.c.key_id.nullable is True

    openapi = build_openapi(
        Stack,
        [Calls],
        base_url="/api",
        config_graph=Calls.get_config(prefix="/api"),
    )
    operation = openapi["paths"]["/api/consumer_hybrid_api_keys/{key_id}"]["get"]
    assert operation["parameters"] == [
        {
            "name": "key_id",
            "in": "path",
            "required": True,
            "schema": {"type": "string"},
        }
    ]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "type": "object",
        "additionalProperties": {"type": "string"},
    }


def test_unused_hybrid_field_name_collision_does_not_reject_composition() -> None:
    class Primary(BaseModel):
        __tablename__ = "hybrid_unused_collision_primary"

        reference: str

    class Secondary(BaseModel):
        __tablename__ = "hybrid_unused_collision_secondary"

        reference: int

    class Hybrid(Stack(Primary, Secondary)):
        @GET("health")
        def health(self, verbose: bool = False):
            return {"verbose": verbose}

    route = _route(Hybrid, "health")

    assert route.type_info.parameters == {"verbose": bool}


class _CreateOwnerRequest(RequestModel):
    title: str


def test_typed_parameter_named_like_sibling_field_keeps_authored_type() -> None:
    class Owner(BaseModel):
        __tablename__ = "sibling_typed_owners"

        title: Mapped[str] = mapped_column(String(80), nullable=False)

    class Event(BaseModel):
        __tablename__ = "sibling_typed_events"

        payload: Mapped[dict] = mapped_column(
            JSON, nullable=False, default=dict, doc="Stored event payload."
        )

    class Owners(Stack(Owner, Event)):
        @POST("create")
        def create(self, payload: _CreateOwnerRequest) -> dict:
            return {}

        @POST("record")
        def record(self, payload):
            return {}

    create = _endpoint_type_info(Owners, "create")
    record = _endpoint_type_info(Owners, "record")

    assert create.parameters == {"payload": _CreateOwnerRequest}
    assert create.parameter_descriptions.get("payload") != "Stored event payload."
    assert record.parameters == {"payload": dict}
    assert record.parameter_descriptions == {"payload": "Stored event payload."}


def test_typed_route_parameter_named_like_sibling_field_keeps_authored_type() -> None:
    class Primary(BaseModel):
        __tablename__ = "sibling_typed_route_primary"

        title: str

    class Companion(BaseModel):
        __tablename__ = "sibling_typed_route_companion"

        reference: int

    class Hybrids(Stack(Primary, Companion)):
        @GET("{reference}")
        def by_reference(self, reference: str):
            return {"reference": reference}

    assert _endpoint_type_info(Hybrids, "by_reference").parameters == {"reference": str}


def test_compatible_typed_parameter_named_like_sibling_field_keeps_field_binding() -> None:
    class Primary(BaseModel):
        __tablename__ = "sibling_compatible_primary"

        title: str

    class Companion(BaseModel):
        __tablename__ = "sibling_compatible_companion"

        reference: Mapped[int] = mapped_column(Integer, doc="Companion reference.")

    class Hybrids(Stack(Primary, Companion)):
        @GET("{reference}")
        def by_reference(self, reference: int | None = None):
            return {"reference": reference}

    type_info = _endpoint_type_info(Hybrids, "by_reference")

    assert type_info.parameters == {"reference": int | None}
    assert type_info.parameter_descriptions == {"reference": "Companion reference."}


def test_typed_parameter_named_like_primary_field_still_asserts_field_type() -> None:
    class Primary(BaseModel):
        __tablename__ = "sibling_primary_assertion_primary"

        reference: str

    class Companion(BaseModel):
        __tablename__ = "sibling_primary_assertion_companion"

        reference: int

    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH: Hybrids.by_reference"):

        class Hybrids(Stack(Primary, Companion)):
            @GET("{reference}")
            def by_reference(self, reference: int):
                return {"reference": reference}


def test_typed_parameter_named_like_stack_field_still_asserts_field_type() -> None:
    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH: Items.create"):

        class Items(Stack(BaseModel)):
            __tablename__ = "sibling_stack_field_assertion_items"

            payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

            @POST("create")
            def create(self, payload: _CreateOwnerRequest):
                return {}


def test_typed_parameter_named_like_constellation_field_keeps_authored_type() -> None:
    class Document(BaseModel):
        __tablename__ = "sibling_constellation_documents"

        title: str

    class Revision(Constellation):
        __tablename__ = "{primary_table}_sibling_revisions"

        revision: int

    class Documents(Stack(Document, Revision)):
        @GET("{revision}")
        def by_revision(self, revision: str):
            return {"revision": revision}

        @GET("latest/{revision}")
        def latest(self, revision):
            return {"revision": revision}

    assert _endpoint_type_info(Documents, "by_revision").parameters == {"revision": str}
    assert _endpoint_type_info(Documents, "latest").parameters == {"revision": int}


def test_typed_parameter_named_like_second_hybrid_stack_field_keeps_authored_type() -> None:
    class Primary(BaseModel):
        __tablename__ = "sibling_hybrid_primary"

        title: str

    class Secondary(BaseModel):
        __tablename__ = "sibling_hybrid_secondary"

        payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    class First(Stack(Primary)):
        pass

    class Second(Stack(Secondary)):
        pass

    class Tracker(compose_hybrid(First, Second)):
        pass

    def create(self, payload: _CreateOwnerRequest, title: str):
        return {}

    assert endpoint_type_info(Tracker, create).parameters == {
        "payload": _CreateOwnerRequest,
        "title": str,
    }

    def rename(self, title: int):
        return {}

    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH: Tracker.rename"):
        endpoint_type_info(Tracker, rename)


def test_typed_parameter_named_like_constellation_factory_primary_field_asserts_type() -> None:
    from stackemic import Constellation_factory

    class Account(BaseModel):
        __tablename__ = "sibling_factory_primary_accounts"

        name: str

    class Ledger(BaseModel):
        __tablename__ = "sibling_factory_primary_ledgers"

        entry: int

    class Accounts(Constellation_factory(Account, Ledger)):
        pass

    def rename(self, name: int):
        return {}

    def record(self, entry: str):
        return {}

    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH: Accounts.rename"):
        endpoint_type_info(Accounts, rename)
    assert endpoint_type_info(Accounts, record).parameters == {"entry": str}


def test_hybrid_endpoint_infers_constellation_fields() -> None:
    class KnowledgeBase(BaseModel):
        __tablename__ = "hybrid_constellation_knowledge_bases"

        kb_id: str

    class Revision(Constellation):
        __tablename__ = "{primary_table}_revisions"

        revision: int

    class KnowledgeBases(Stack(KnowledgeBase, Revision)):
        @GET("{kb_id}/revisions/{revision}")
        def revision(self, kb_id, revision):
            return {"kb_id": kb_id, "revision": revision}

    route = _route(KnowledgeBases, "revision")

    assert route.type_info.parameters == {"kb_id": str, "revision": int}


def test_conflicting_same_named_fields_keep_first_owner_description() -> None:
    class Primary(BaseModel):
        __tablename__ = "ownership_description_primary"

        reference: Mapped[str] = mapped_column(String(50), doc="Primary reference description.")

    class Companion(BaseModel):
        __tablename__ = "ownership_description_companion"

        reference: Mapped[str] = mapped_column(String(50), doc="Companion reference description.")

    class Hybrids(Stack(Primary, Companion)):
        @GET("{reference}")
        def by_reference(self, reference):
            return {"reference": reference}

    type_info = _endpoint_type_info(Hybrids, "by_reference")

    assert type_info.parameters["reference"] is str
    assert type_info.parameter_descriptions == {
        "reference": "Primary reference description.",
    }


def test_companion_fields_resolve_descriptions_from_their_owning_models() -> None:
    class KnowledgeBase(BaseModel):
        __tablename__ = "ownership_description_knowledge_bases"

        kb_id: Mapped[str] = mapped_column(String(50), doc="Knowledge base identifier.")

    class KnowledgeChunk(BaseModel):
        __tablename__ = "ownership_description_knowledge_chunks"

        chunk_index: Mapped[int] = mapped_column(Integer, doc="Chunk position within the base.")

    class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
        @GET("{kb_id}/chunks/{chunk_index}")
        def chunk(self, kb_id, chunk_index):
            return {"kb_id": kb_id, "chunk_index": chunk_index}

    type_info = _endpoint_type_info(KnowledgeBases, "chunk")

    assert type_info.parameters == {"kb_id": str, "chunk_index": int}
    assert type_info.parameter_descriptions == {
        "kb_id": "Knowledge base identifier.",
        "chunk_index": "Chunk position within the base.",
    }


def test_inherited_field_descriptions_follow_the_binding_owner() -> None:
    class Parent(BaseModel):
        __tablename__ = "ownership_description_parents"

        item_code: Mapped[str] = mapped_column(String(50), doc="Inherited item code.")

    class Child(Parent):
        @GET("{item_code}")
        def by_code(self, item_code):
            return {"item_code": item_code}

    type_info = _endpoint_type_info(Child, "by_code")

    assert type_info.parameters["item_code"] is str
    assert type_info.parameter_descriptions == {"item_code": "Inherited item code."}


def test_explicit_endpoint_annotation_descriptions_beat_field_bindings() -> None:
    class Items(BaseModel):
        __tablename__ = "ownership_description_items"

        item_code: Mapped[str] = mapped_column(String(50), doc="Field-level item code.")

    class ItemActions(Stack(Items)):
        @GET("{item_code}")
        def by_code(
            self,
            item_code: Annotated[str, _DescribedMetadata("Annotation-level item code.")],
        ):
            return {"item_code": item_code}

    type_info = _endpoint_type_info(ItemActions, "by_code")

    assert type_info.parameters["item_code"] is str
    assert type_info.parameter_descriptions == {"item_code": "Annotation-level item code."}


def test_endpoint_docs_and_derived_arguments_resolve_central_precedence() -> None:
    class Tasks(BaseModel):
        __tablename__ = "ownership_description_tasks"

        done: Mapped[bool | None] = mapped_column(Boolean, doc="Model-level completion filter.")

    class TaskActions(Stack(Tasks)):
        @GET("search", doc={"parameters": {"done": "Explicit completion filter."}})
        def search(self, done, limit: int = 10):
            """Search tasks.

            Args:
                done: Parsed completion filter.
                limit: Maximum number of returned tasks.
            """
            return {"done": done, "limit": limit}

    type_info = _endpoint_type_info(TaskActions, "search")

    assert type_info.parameters["limit"] is int
    assert type_info.parameter_descriptions == {
        "done": "Explicit completion filter.",
        "limit": "Maximum number of returned tasks.",
    }


def test_undocumented_fields_and_arguments_stay_absent() -> None:
    class Plain(BaseModel):
        __tablename__ = "ownership_description_plain_items"

        item_code: Mapped[str] = mapped_column(String(50))

    class PlainActions(Stack(Plain)):
        @GET("{item_code}")
        def by_code(self, item_code, verbose: bool = False):
            """Fetch one item."""
            return {"item_code": item_code}

    type_info = _endpoint_type_info(PlainActions, "by_code")

    assert type_info.parameters == {"item_code": str, "verbose": bool}
    assert type_info.parameter_descriptions == {}


def test_single_model_stack_subclass_keeps_own_field_inference() -> None:
    class Item(Stack(BaseModel)):
        __tablename__ = "single_stack_field_items"

        item_code: str

        @GET("{item_code}")
        def by_code(self, item_code):
            return {"item_code": item_code}

    route = _route(Item, "by_code")

    assert route.type_info.parameters["item_code"] is str


def test_graph_construction_preserves_root_method_descriptions() -> None:
    class Notes(BaseModel):
        __tablename__ = "graph_description_notes"

        note_code: Mapped[str] = mapped_column(String(50), doc="Root note identifier.")

        def get(self, note_code):
            """List notes.

            Args:
                note_code: Parsed root note filter.
            """
            return {"note_code": note_code}

    class NotesApi(Stack(Notes)):
        pass

    route = _route(NotesApi, "get")

    assert route.type_info.parameters == {"note_code": str}
    assert route.type_info.parameter_descriptions == {
        "note_code": "Parsed root note filter.",
    }


def test_graph_construction_preserves_decorated_endpoint_descriptions() -> None:
    class Tickets(BaseModel):
        __tablename__ = "graph_description_tickets"

        ticket_code: Mapped[str] = mapped_column(String(50), doc="Ticket identifier.")

    class TicketActions(Stack(Tickets)):
        @GET("{ticket_code}", doc={"parameters": {"verbose": "Explicit verbosity note."}})
        def by_code(self, ticket_code, verbose: bool = False):
            """Fetch one ticket.

            Args:
                ticket_code: Parsed ticket identifier.
                verbose: Parsed verbosity switch.
            """
            return {"ticket_code": ticket_code, "verbose": verbose}

    route = _route(TicketActions, "by_code")
    cached_route = _route(TicketActions, "by_code")

    assert route.type_info.parameters == {"ticket_code": str, "verbose": bool}
    assert route.type_info.parameter_descriptions == {
        "ticket_code": "Parsed ticket identifier.",
        "verbose": "Explicit verbosity note.",
    }
    assert cached_route.type_info.parameter_descriptions == {
        "ticket_code": "Parsed ticket identifier.",
        "verbose": "Explicit verbosity note.",
    }


def test_graph_construction_preserves_hybrid_route_descriptions() -> None:
    class KnowledgeBase(BaseModel):
        __tablename__ = "graph_description_knowledge_bases"

        kb_id: Mapped[str] = mapped_column(String(50), doc="Knowledge base identifier.")

    class KnowledgeChunk(BaseModel):
        __tablename__ = "graph_description_knowledge_chunks"

        chunk_index: Mapped[int] = mapped_column(Integer, doc="Chunk position within the base.")

    class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
        @GET("{kb_id}/chunks/{chunk_index}")
        def chunk(self, kb_id, chunk_index):
            return {"kb_id": kb_id, "chunk_index": chunk_index}

    route = _route(KnowledgeBases, "chunk")

    assert route.type_info.parameters == {"kb_id": str, "chunk_index": int}
    assert route.type_info.parameter_descriptions == {
        "kb_id": "Knowledge base identifier.",
        "chunk_index": "Chunk position within the base.",
    }


def test_scoped_mounts_keep_their_own_descriptions_and_serialization() -> None:
    class Items(BaseModel):
        __tablename__ = "graph_description_scoped_items"

        item_code: Mapped[str] = mapped_column(String(50), doc="Scoped item identifier.")

    class FirstMount(Stack(Items)):
        @GET("{item_code}")
        def by_code(self, item_code):
            return {"item_code": item_code}

    class SecondMount(Stack(Items)):
        @GET("{item_code}")
        def by_code(self, item_code):
            return {"item_code": item_code}

    first_routes = [
        route for route in FirstMount.get_config().routes if route.method_name == "by_code"
    ]
    second_routes = [
        route for route in SecondMount.get_config().routes if route.method_name == "by_code"
    ]

    assert len(first_routes) == len(second_routes) == 1
    first_route = first_routes[0]
    second_route = second_routes[0]
    assert first_route.stack_scope_id != second_route.stack_scope_id
    assert first_route.id != second_route.id
    for route in (first_route, second_route):
        assert route.type_info.parameter_descriptions == {
            "item_code": "Scoped item identifier.",
        }
        assert route.type_info.parameters["item_code"] is str
        serialized_type_info = route.to_dict()["type_info"]
        assert serialized_type_info["parameter_descriptions"] == {
            "item_code": "Scoped item identifier.",
        }


def test_undocumented_graph_routes_omit_descriptions_from_serialization() -> None:
    class Plain(BaseModel):
        __tablename__ = "graph_description_plain_items"

        item_code: Mapped[str] = mapped_column(String(50))

    class PlainActions(Stack(Plain)):
        @GET("{item_code}")
        def by_code(self, item_code, verbose: bool = False):
            """Fetch one item."""
            return {"item_code": item_code}

    route = _route(PlainActions, "by_code")

    assert route.type_info.parameter_descriptions == {}
    assert "parameter_descriptions" not in route.to_dict()["type_info"]
