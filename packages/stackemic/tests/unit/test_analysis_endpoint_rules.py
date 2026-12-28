from pathlib import Path

from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_endpoint import check_endpoint_signatures
from stackemic.tooling.analysis.source_index import index_source


def test_endpoint_route_metadata_diagnostics_stay_in_endpoint_rules() -> None:
    source_index = index_source(
        Path("/tmp/source.py"),
        """
from stackemic import Model, GET

class User(Model):
    @GET("/users", tags="source")
    def list(self):
        return []
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "source:User": MetadataModel(
                name="User",
                module="source",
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
                owner_id="source:User",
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
        source_module="source",
    )

    diagnostics = check_endpoint_signatures(document)
    codes = {diag.code for diag in diagnostics}
    assert "STACKEMIC_ROUTE_OPTION_MISMATCH" in codes
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" not in codes


def test_option_that_the_app_graph_does_not_record_is_not_a_mismatch() -> None:
    """The graph holds `auth=False` as a policy, not as an option named `auth`."""
    source_index = index_source(
        Path("/tmp/source.py"),
        """
from stackemic import Model, GET

class User(Model):
    @GET(auth=False)
    def list(self):
        return []
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "source:User": MetadataModel(
                name="User", module="source", tablename="users", route_base="users", fields=()
            )
        },
        routes=(
            MetadataRoute(
                id="User:GET:/users",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                owner_id="source:User",
                options={"stream": False, "policies": {"auth": {"enabled": False}}},
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(source_index, metadata_snapshot, source_module="source")

    codes = {diag.code for diag in check_endpoint_signatures(document)}

    assert "STACKEMIC_ROUTE_OPTION_MISMATCH" not in codes


def test_signature_diagnostics_flow_through_run_all_rules() -> None:
    source_index = index_source(
        Path("/tmp/source.py"),
        """
from stackemic import Model, GET

class User(Model):
    @GET("/users")
    def list(name):
        return name
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "source:User": MetadataModel(
                name="User",
                module="source",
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
                owner_id="source:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="source",
    )

    codes = {diag.code for diag in run_all_rules(document)}
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in codes
