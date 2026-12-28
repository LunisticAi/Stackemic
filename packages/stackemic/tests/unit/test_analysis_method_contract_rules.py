from pathlib import Path

from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import (
    reconcile_source_metadata,
    reconcile_source_without_metadata,
)
from stackemic.tooling.analysis.rules_endpoint import check_endpoint_signatures
from stackemic.tooling.analysis.rules_method_contract import check_method_contracts
from stackemic.tooling.analysis.source_index import index_source


def test_endpoint_rules_keep_route_metadata_mismatch_diagnostics() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    @GET("/users", tags="source")
    def list(self):
        return []
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.models.user:User": MetadataModel(
                name="User",
                module="project.models.user",
                tablename="users",
                route_base="users",
                fields=(),
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="project.models.user:User",
                options={"tags": "metadata"},
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.models.user",
    )

    endpoint_codes = {diag.code for diag in check_endpoint_signatures(document)}
    assert "STACKEMIC_ROUTE_OPTION_MISMATCH" in endpoint_codes
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" not in endpoint_codes


def test_run_all_rules_emits_signature_diagnostics_from_method_contracts() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @GET("/users")
    def list(status):
        return status
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.models.user:User": MetadataModel(
                name="User",
                module="project.models.user",
                tablename="users",
                route_base="users",
                fields=(),
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="project.models.user:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.models.user",
    )

    codes = {diag.code for diag in run_all_rules(document)}
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in codes


def test_path_converter_parameter_matches_handler_argument() -> None:
    source_index = index_source(
        Path("/tmp/project/models/model.py"),
        """
class Model(BaseModel):
    @GET("/models/{model_id:path}")
    def read(self, model_id: str) -> dict:
        return {"model_id": model_id}
""",
    )
    document = reconcile_source_metadata(
        source_index,
        MetadataSnapshot(
            config={},
            models={
                "project.models.model:Model": MetadataModel(
                    name="Model",
                    module="project.models.model",
                    tablename="models",
                    route_base="models",
                    fields=(),
                )
            },
            routes=(
                MetadataRoute(
                    id="Model:GET:/models/{model_id:path}",
                    owner="Model",
                    path="/models/{model_id:path}",
                    http_method="GET",
                    method_name="read",
                    authored_route="models/{model_id:path}",
                    owner_id="project.models.model:Model",
                ),
            ),
            stacks={},
            source=MetadataSource(),
            artifacts=MetadataArtifacts(),
        ),
        source_module="project.models.model",
    )

    codes = {diag.code for diag in check_method_contracts(document)}
    assert "STACKEMIC_ROUTE_PARAM_MISSING" not in codes


def test_legacy_blocked_single_mode_metadata_does_not_restrict_authored_endpoint() -> None:
    document = _document_for_method_state(
        {
            "mode_plans": {},
            "blocked_modes": {"single": ["unsupported_operation:execute"]},
        }
    )
    diagnostics = check_method_contracts(document)
    codes = {item.code for item in diagnostics}
    assert "STACKEMIC_METHOD_MODE_UNSUPPORTED" not in codes
    assert "STACKEMIC_METHOD_RAW_SQL_UNSUPPORTED" not in codes
    assert "STACKEMIC_METHOD_UNSUPPORTED_OPERATION" not in codes


def test_legacy_blocked_bulk_mode_metadata_does_not_restrict_authored_endpoint() -> None:
    document = _document_for_method_state(
        {
            "mode_plans": {},
            "blocked_modes": {"bulk": ["grouped_input_required"]},
        }
    )
    diagnostics = check_method_contracts(document)
    assert "STACKEMIC_METHOD_MODE_UNSUPPORTED" not in {item.code for item in diagnostics}


def test_legacy_raw_sql_method_state_reason_is_ignored() -> None:
    document = _document_for_method_state(
        {
            "mode_plans": {},
            "blocked_modes": {"single": ["raw_sql_not_supported"]},
        }
    )
    diagnostics = check_method_contracts(document)
    assert not any(item.code == "STACKEMIC_METHOD_RAW_SQL_UNSUPPORTED" for item in diagnostics)


def test_legacy_unsupported_session_operation_reason_is_ignored() -> None:
    document = _document_for_method_state(
        {
            "mode_plans": {},
            "blocked_modes": {"single": ["unsupported_operation:execute"]},
            "session_calls": [{"diagnostics": ["unsupported_operation:execute"]}],
        }
    )
    diagnostics = check_method_contracts(document)
    assert not any(item.code == "STACKEMIC_METHOD_UNSUPPORTED_OPERATION" for item in diagnostics)


def _document_for_method_state(method_state: dict[str, object]):
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    status: str

    @GET("/users")
    def list(self, status):
        return status
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.models.user:User": MetadataModel(
                name="User",
                module="project.models.user",
                tablename="users",
                route_base="users",
                fields=(),
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="project.models.user:User",
                doc={"method_state": method_state},
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.models.user",
    )
    assert len(document.method_contracts) == 1
    return document


def test_field_type_mismatch_ignores_typed_parameters_named_like_sibling_fields() -> None:
    source_index = index_source(
        Path("/tmp/project/models/owners.py"),
        """
class Owner(BaseModel):
    title: str

class Event(BaseModel):
    payload: dict

class Owners(Stack(Owner, Event)):
    @POST("create")
    def create(self, payload: CreateRequest, title: int):
        return {}
""",
    )
    document = reconcile_source_without_metadata(source_index)

    mismatches = [
        diag.message
        for diag in run_all_rules(document)
        if diag.code == "STACKEMIC_FIELD_PARAM_TYPE_MISMATCH"
    ]
    assert mismatches == ["Field parameter 'title' expected 'str' but authored 'int'"]


def test_plain_python_methods_get_no_contract_diagnostics() -> None:
    source_index = index_source(
        Path("/tmp/project/models/user.py"),
        """
class User(BaseModel):
    @staticmethod
    def tool(x: int) -> int:
        return x

    @classmethod
    def make(cls) -> int:
        return 1

    def _hidden(row) -> int:
        return 1

    def helper(row) -> int:
        return 1
""",
    )
    document = reconcile_source_without_metadata(source_index)

    diagnostics = run_all_rules(document)
    self_required = [d for d in diagnostics if d.code == "STACKEMIC_ENDPOINT_SELF_REQUIRED"]
    assert len(self_required) == 1
    assert "helper" in self_required[0].message
    assert "STACKEMIC_ENDPOINT_CLS_FORBIDDEN" not in {d.code for d in diagnostics}
    external = [d for d in diagnostics if d.code == "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED"]
    assert len(external) == 1
