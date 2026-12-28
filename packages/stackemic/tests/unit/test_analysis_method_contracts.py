from dataclasses import replace
from pathlib import Path

from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.method_contracts import build_method_contracts
from stackemic.tooling.analysis.reconciler import (
    reconcile_source_metadata,
    reconcile_source_without_metadata,
)
from stackemic.tooling.analysis.source_index import index_source

_SOURCE_MODULE = "project.models.user"
_MODEL_ID = f"{_SOURCE_MODULE}:User"


def _contract_for(source: str):
    source_index = index_source(Path("/tmp/project/models/user.py"), source)
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            _MODEL_ID: MetadataModel(
                name="User",
                module=_SOURCE_MODULE,
                tablename="users",
                route_base="users",
                fields=(
                    MetadataField(name="status", type="str"),
                    MetadataField(name="category", type="UUID"),
                ),
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users/{id}",
                owner="User",
                path="/users/{id}",
                http_method="GET",
                method_name="get",
                authored_route="users/{id}",
                owner_id=_MODEL_ID,
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module=_SOURCE_MODULE,
    )
    contracts = build_method_contracts(document)
    assert len(contracts) == 1
    return contracts[0]


def _metadata_snapshot(routes):
    return MetadataSnapshot(
        config={},
        models={
            _MODEL_ID: MetadataModel(
                name="User",
                module=_SOURCE_MODULE,
                tablename="users",
                route_base="users",
                fields=(
                    MetadataField(name="status", type="str"),
                    MetadataField(name="category", type="UUID"),
                ),
            )
        },
        routes=tuple(replace(route, owner_id=route.owner_id or _MODEL_ID) for route in routes),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )


def test_hybrid_surface_parameters_use_composed_source_model_fields() -> None:
    source_index = index_source(
        Path("/tmp/project/models/knowledge.py"),
        """
class KnowledgeBase(BaseModel):
    kb_id: str

class KnowledgeChunk(BaseModel):
    chunk_index: int

class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
    @GET("{kb_id}/chunks/{chunk_index}")
    def chunk(self, kb_id, chunk_index):
        return {"kb_id": kb_id, "chunk_index": chunk_index}
""",
    )
    document = reconcile_source_without_metadata(source_index)

    contract = next(
        contract for contract in build_method_contracts(document) if contract.method_name == "chunk"
    )
    parameters = {parameter.name: parameter for parameter in contract.parameters}

    assert parameters["kb_id"].role == "route"
    assert parameters["kb_id"].field_backed is True
    assert parameters["kb_id"].resolved_type == "str"
    assert parameters["kb_id"].requires_source_annotation is False
    assert parameters["chunk_index"].role == "route"
    assert parameters["chunk_index"].field_backed is True
    assert parameters["chunk_index"].resolved_type == "int"
    assert parameters["chunk_index"].requires_source_annotation is False


_SIBLING_FIELD_SOURCE = """
class Owner(BaseModel):
    title: str
    reference: str

class Event(BaseModel):
    payload: dict
    reference: int
    chunk_index: int

class Owners(Stack(Owner, Event)):
    @POST("create")
    def create(self, payload: CreateRequest):
        return {}

    @POST("record")
    def record(self, payload):
        return {}

    @GET("chunks/{chunk_index}")
    def chunk(self, chunk_index: str):
        return {}

    @GET("references/{reference}")
    def by_reference(self, reference: int):
        return {}
"""


def _sibling_field_parameters(method_name: str):
    source_index = index_source(Path("/tmp/project/models/owners.py"), _SIBLING_FIELD_SOURCE)
    document = reconcile_source_without_metadata(source_index)
    contract = next(
        contract
        for contract in build_method_contracts(document)
        if contract.method_name == method_name
    )
    return {parameter.name: parameter for parameter in contract.parameters}


def test_typed_parameter_named_like_sibling_field_is_external() -> None:
    payload = _sibling_field_parameters("create")["payload"]

    assert payload.role == "external"
    assert payload.field_backed is False
    assert payload.resolved_type == "CreateRequest"
    assert payload.annotation_matches_model is None


def test_untyped_parameter_named_like_sibling_field_uses_sibling_type() -> None:
    payload = _sibling_field_parameters("record")["payload"]

    assert payload.role == "field"
    assert payload.field_backed is True
    assert payload.resolved_type == "dict"


def test_typed_route_parameter_named_like_sibling_field_keeps_authored_type() -> None:
    chunk_index = _sibling_field_parameters("chunk")["chunk_index"]

    assert chunk_index.role == "route"
    assert chunk_index.field_backed is False
    assert chunk_index.resolved_type == "str"


def test_typed_parameter_named_like_primary_field_still_records_mismatch() -> None:
    reference = _sibling_field_parameters("by_reference")["reference"]

    assert reference.field_backed is True
    assert reference.resolved_type == "str"
    assert reference.annotation_matches_model is False


def test_hybrid_surface_uses_metadata_fields_for_imported_composed_models() -> None:
    source_index = index_source(
        Path("/tmp/project/api/knowledge.py"),
        """
class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
    @GET("{kb_id}/chunks/{chunk_index}")
    def chunk(self, kb_id, chunk_index):
        return {"kb_id": kb_id, "chunk_index": chunk_index}
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.models:KnowledgeBase": MetadataModel(
                name="KnowledgeBase",
                module="project.models",
                tablename="knowledge_bases",
                route_base="knowledge_bases",
                fields=(MetadataField(name="kb_id", type="str"),),
            ),
            "project.models:KnowledgeChunk": MetadataModel(
                name="KnowledgeChunk",
                module="project.models",
                tablename="knowledge_chunks",
                route_base="knowledge_chunks",
                fields=(MetadataField(name="chunk_index", type="int"),),
            ),
        },
        routes=(),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.api.knowledge",
    )

    contract = next(
        contract for contract in build_method_contracts(document) if contract.method_name == "chunk"
    )
    parameters = {parameter.name: parameter for parameter in contract.parameters}

    assert parameters["kb_id"].role == "route"
    assert parameters["kb_id"].field_backed is True
    assert parameters["kb_id"].resolved_type == "str"
    assert parameters["kb_id"].type_source == "metadata_field"
    assert parameters["chunk_index"].role == "route"
    assert parameters["chunk_index"].field_backed is True
    assert parameters["chunk_index"].resolved_type == "int"
    assert parameters["chunk_index"].type_source == "metadata_field"


def test_field_backed_param_uses_source_field_annotation() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.role == "field"
    assert field_param.resolved_type == "str"
    assert field_param.type_source == "source_field"
    assert field_param.requires_source_annotation is False
    assert field_param.field_backed is True
    assert field_param.annotation_matches_model is None


def test_compatible_typed_field_parameter_is_a_checked_assertion() -> None:
    contract = _contract_for(
        """
from typing import Optional

class User(BaseModel):
    status: str | None

    @GET("/users/{id}")
    def get(self, status: Optional[str]):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.resolved_type == "str | None"
    assert field_param.source_annotation == "Optional[str]"
    assert field_param.annotation_matches_model is True


def test_incompatible_typed_field_parameter_records_expected_and_actual_types() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status: int):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.resolved_type == "str"
    assert field_param.source_annotation == "int"
    assert field_param.annotation_matches_model is False


def test_non_nullable_field_accepts_optional_request_nullability() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status: str | None = None):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.model_type == "str"
    assert field_param.resolved_type == "str | None"
    assert field_param.annotation_matches_model is True


def test_mapped_field_accepts_optional_request_nullability() -> None:
    contract = _contract_for(
        """
from stackemic.schema import Mapped

class User(BaseModel):
    status: Mapped[str]

    @GET("/users/{id}")
    def get(self, status: str | None = None):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.model_type == "str"
    assert field_param.resolved_type == "str | None"
    assert field_param.annotation_matches_model is True


def test_non_nullable_field_rejects_nullable_annotation_without_none_default() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status: str | None):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.model_type == "str"
    assert field_param.resolved_type == "str"
    assert field_param.annotation_matches_model is False


def test_non_nullable_field_rejects_unrelated_optional_widening() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status: str | int | None = None):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.model_type == "str"
    assert field_param.resolved_type == "str"
    assert field_param.annotation_matches_model is False


def test_route_role_is_preserved_when_parameter_is_model_field_backed() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    id: str

    @GET("/users/{id}")
    def get(self, id: str):
        return id
"""
    )

    route_param = next(param for param in contract.parameters if param.name == "id")
    assert route_param.role == "route"
    assert route_param.field_backed is True
    assert route_param.resolved_type == "str"
    assert route_param.annotation_matches_model is True


def test_field_backed_param_falls_back_to_metadata_type() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    category = None

    @GET("/users/{id}")
    def get(self, category):
        return category
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "category")
    assert field_param.role == "field"
    assert field_param.resolved_type == "UUID"
    assert field_param.type_source == "metadata_field"


def test_metadata_only_field_is_reconciled_and_checked() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    @GET("/users/{id}")
    def get(self, category: UUID):
        return category
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "category")
    assert field_param.role == "field"
    assert field_param.field_backed is True
    assert field_param.resolved_type == "UUID"
    assert field_param.annotation_matches_model is True


def test_source_field_wins_over_stale_metadata_type() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    category: str

    @GET("/users/{id}")
    def get(self, category: str):
        return category
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "category")
    assert field_param.resolved_type == "str"
    assert field_param.type_source == "source_field"
    assert field_param.annotation_matches_model is True


def test_external_param_uses_concrete_source_annotation() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, request: dict[str, int]):
        return request
"""
    )

    external_param = next(param for param in contract.parameters if param.name == "request")
    assert external_param.role == "external"
    assert external_param.source_annotation == "dict[str, int]"
    assert external_param.resolved_type == "dict[str, int]"
    assert external_param.requires_source_annotation is True


def test_external_param_without_annotation_is_unresolved() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, request):
        return request
"""
    )

    external_param = next(param for param in contract.parameters if param.name == "request")
    assert external_param.role == "external"
    assert external_param.source_annotation is None
    assert external_param.resolved_type is None
    assert external_param.requires_source_annotation is True


def test_external_param_any_annotation_is_unresolved() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, request: Any):
        return request
"""
    )

    external_param = next(param for param in contract.parameters if param.name == "request")
    assert external_param.role == "external"
    assert external_param.source_annotation == "Any"
    assert external_param.resolved_type is None


def test_module_local_field_alias_is_a_compatible_checked_assertion() -> None:
    contract = _contract_for(
        """
Alias = str

class User(BaseModel):
    status: Alias

    @GET("/users/{id}")
    def get(self, status: str):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.resolved_type == "str"
    assert field_param.annotation_matches_model is True


def test_module_local_any_alias_remains_forbidden_for_external_parameters() -> None:
    contract = _contract_for(
        """
from typing import Any
Alias = Any

class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, request: Alias):
        return request
"""
    )

    external_param = next(param for param in contract.parameters if param.name == "request")
    assert external_param.role == "external"
    assert external_param.source_annotation == "Alias"
    assert external_param.resolved_type is None


def test_import_qualified_any_alias_chain_remains_forbidden_for_external_parameters() -> None:
    contract = _contract_for(
        """
import typing as t
Direct = t.Any
Middle = Direct
Alias = Middle

class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, request: Alias):
        return request
"""
    )

    external_param = next(param for param in contract.parameters if param.name == "request")
    assert external_param.role == "external"
    assert external_param.source_annotation == "Alias"
    assert external_param.resolved_type is None


def test_multi_level_field_alias_is_a_compatible_checked_assertion() -> None:
    contract = _contract_for(
        """
Concrete = str
Middle = Concrete
Alias = Middle

class User(BaseModel):
    status: Alias

    @GET("/users/{id}")
    def get(self, status: str):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.resolved_type == "str"
    assert field_param.annotation_matches_model is True


def test_explicit_type_alias_declaration_normalizes_optional_forward_reference() -> None:
    contract = _contract_for(
        """
from typing import Optional, TypeAlias
Maybe: TypeAlias = Optional
Status: TypeAlias = str

class User(BaseModel):
    status: Maybe[Status]

    @GET("/users/{id}")
    def get(self, status: str | None):
        return status
"""
    )

    field_param = next(param for param in contract.parameters if param.name == "status")
    assert field_param.resolved_type == "str | None"
    assert field_param.annotation_matches_model is True


def test_self_is_classified_as_endpoint_context() -> None:
    contract = _contract_for(
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status):
        return status
"""
    )

    self_param = contract.parameters[0]
    assert self_param.role == "self"
    assert self_param.resolved_type == "EndpointContext"
    assert self_param.type_source == "endpoint_context"


def test_method_state_metadata_does_not_change_authored_contract() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status):
        return status
""",
    )
    metadata_snapshot = _metadata_snapshot(
        (
            MetadataRoute(
                id="User:GET:/users/{id}",
                owner="User",
                path="/users/{id}",
                http_method="GET",
                method_name="get",
                authored_route="users/{id}",
                doc={
                    "method_state": {
                        "mode_plans": {
                            "single": {
                                "strategy": "single",
                                "metadata": {"execution_engine": "runtime"},
                            }
                        },
                        "blocked_modes": {
                            "bulk": ["unsupported_operation:execute", "raw_sql_not_supported"],
                            "batch": ["grouped_input_required"],
                        },
                        "session_calls": [
                            {"diagnostics": ["unsupported_operation:execute"]},
                        ],
                    }
                },
            ),
        )
    )
    contract = build_method_contracts(
        reconcile_source_metadata(
            source_index,
            metadata_snapshot,
            source_module=_SOURCE_MODULE,
        )
    )[0]

    assert contract.method_name == "get"
    assert contract.route_id == "User:GET:/users/{id}"
    assert {parameter.name for parameter in contract.parameters} == {"self", "status"}
    assert not hasattr(contract, "modes")
    assert not hasattr(contract, "unsupported_operations")


def test_metadata_route_does_not_require_method_state() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @GET("/users/{id}")
    def get(self, status):
        return status
""",
    )
    metadata_snapshot = _metadata_snapshot(
        (
            MetadataRoute(
                id="User:GET:/users/{id}",
                owner="User",
                path="/users/{id}",
                http_method="GET",
                method_name="get",
                authored_route="users/{id}",
            ),
        )
    )
    contract = build_method_contracts(
        reconcile_source_metadata(
            source_index,
            metadata_snapshot,
            source_module=_SOURCE_MODULE,
        )
    )[0]

    assert contract.route_id == "User:GET:/users/{id}"
    assert contract.metadata is not None
    assert not hasattr(contract, "method_state_available")


def test_bulk_prefixed_authored_method_is_ordinary_contract() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @POST("/users")
    def create(self, status):
        return status

    @POST("/users/bulk")
    def bulk_create(self, status):
        return status
""",
    )
    metadata_snapshot = _metadata_snapshot(
        (
            MetadataRoute(
                id="User:POST:/users",
                owner="User",
                path="/users",
                http_method="POST",
                method_name="create",
                authored_route="users",
            ),
            MetadataRoute(
                id="User:POST:/users/bulk",
                owner="User",
                path="/users/bulk",
                http_method="POST",
                method_name="bulk_create",
                authored_route="users/bulk",
            ),
        )
    )
    contract = next(
        contract
        for contract in build_method_contracts(
            reconcile_source_metadata(
                source_index,
                metadata_snapshot,
                source_module=_SOURCE_MODULE,
            )
        )
        if contract.method_name == "bulk_create"
    )

    assert contract.method_name == "bulk_create"
    assert contract.route_id == "User:POST:/users/bulk"
    assert not hasattr(contract, "explicit_override")
    assert not hasattr(contract, "variant_of")


def test_batch_prefixed_authored_method_is_ordinary_contract() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @POST("/users")
    def create(self, status):
        return status

    @POST("/users/batch")
    def batch_create(self, status):
        return status
""",
    )
    metadata_snapshot = _metadata_snapshot(
        (
            MetadataRoute(
                id="User:POST:/users",
                owner="User",
                path="/users",
                http_method="POST",
                method_name="create",
                authored_route="users",
            ),
            MetadataRoute(
                id="User:POST:/users/batch",
                owner="User",
                path="/users/batch",
                http_method="POST",
                method_name="batch_create",
                authored_route="users/batch",
            ),
        )
    )
    contract = next(
        contract
        for contract in build_method_contracts(
            reconcile_source_metadata(
                source_index,
                metadata_snapshot,
                source_module=_SOURCE_MODULE,
            )
        )
        if contract.method_name == "batch_create"
    )

    assert contract.method_name == "batch_create"
    assert contract.route_id == "User:POST:/users/batch"
    assert not hasattr(contract, "explicit_override")
    assert not hasattr(contract, "variant_of")


def test_custom_route_is_ordinary_authored_contract() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @POST("/users/custom")
    def custom(self, status):
        return status
""",
    )
    metadata_snapshot = _metadata_snapshot(
        (
            MetadataRoute(
                id="User:POST:/users/custom",
                owner="User",
                path="/users/custom",
                http_method="POST",
                method_name="custom",
                authored_route="users/custom",
            ),
        )
    )
    contract = build_method_contracts(
        reconcile_source_metadata(
            source_index,
            metadata_snapshot,
            source_module=_SOURCE_MODULE,
        )
    )[0]

    assert contract.method_name == "custom"
    assert contract.route_id == "User:POST:/users/custom"
    assert not hasattr(contract, "explicit_override")
    assert not hasattr(contract, "variant_of")


def test_legacy_variant_metadata_is_not_exposed_by_authored_contract() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @POST("/users/bulk")
    def bulk_create(self, status):
        return status
""",
    )
    metadata_snapshot = _metadata_snapshot(
        (
            MetadataRoute(
                id="User:POST:/users/bulk",
                owner="User",
                path="/users/bulk",
                http_method="POST",
                method_name="bulk_create",
                authored_route="users/bulk",
                doc={"variant_of": "create"},
            ),
        )
    )
    contract = build_method_contracts(
        reconcile_source_metadata(
            source_index,
            metadata_snapshot,
            source_module=_SOURCE_MODULE,
        )
    )[0]

    assert contract.method_name == "bulk_create"
    assert contract.route_id == "User:POST:/users/bulk"
    assert not hasattr(contract, "variant_of")
    assert not hasattr(contract, "explicit_override")
