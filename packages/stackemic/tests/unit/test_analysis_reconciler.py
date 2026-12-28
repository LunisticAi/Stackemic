from pathlib import Path

from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
    MetadataStack,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source


def test_reconcile_matches_module_plus_model_name() -> None:
    source = Path("/tmp/project/models/user.py")
    text = """
class User(BaseModel):
    @GET("/users/{id}")
    def get(self, id: int):
        return id

class Order(BaseModel):
    @GET("/orders")
    def list(self):
        return []
"""
    source_index = index_source(source, text)

    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "models.user:User": MetadataModel(
                name="User",
                module="models.user",
                tablename="users",
                route_base="users",
                fields=(),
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
                owner_id="models.user:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )

    reconciled = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="models.user",
    )
    assert reconciled.models[0].metadata is not None
    assert reconciled.models[0].metadata_name == "User"
    assert reconciled.models[0].metadata_name == reconciled.models[0].source.name
    assert reconciled.endpoints[0].metadata is not None
    assert reconciled.endpoints[0].metadata_id == "User:GET:/users/{id}"
    assert any(contract.method_name == "get" for contract in reconciled.method_contracts)


def test_reconcile_rejects_name_and_table_match_without_exact_identity() -> None:
    source = Path("/tmp/project/profile.py")
    text = """
class Profile(BaseModel):
    id = None
"""
    source_index = index_source(source, text)

    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "other.models:Profile": MetadataModel(
                name="Profile",
                module="other.models",
                tablename="profile",
                route_base="profile",
                fields=(),
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )

    reconciled = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.profile",
    )
    assert reconciled.models[0].metadata is None
    assert {diagnostic.code for diagnostic in reconciled.diagnostics} == {
        "STACKEMIC_METADATA_RECONCILE_MISS"
    }


def test_reconcile_emits_miss_for_unmatched_models_and_routes() -> None:
    source = Path("/tmp/project/mismatch.py")
    text = """
class User(BaseModel):
    @GET("/users/{id}")
    def show(self, id: int):
        return id
"""
    source_index = index_source(source, text)

    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.mismatch:Other": MetadataModel(
                name="Other",
                module="project.mismatch",
                tablename="other",
                route_base="other",
                fields=(),
            )
        },
        routes=(
            MetadataRoute(
                id="Other:GET:/other",
                owner="Other",
                path="/other",
                http_method="GET",
                method_name="list",
                authored_route="other",
                owner_id="project.mismatch:Other",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )

    reconciled = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.mismatch",
    )
    codes = {diag.code for diag in reconciled.diagnostics}
    assert "STACKEMIC_METADATA_RECONCILE_MISS" in codes
    assert reconciled.unmatched_metadata_models == ("project.mismatch:Other",)
    assert "Other:GET:/other" in reconciled.unmatched_metadata_routes


def test_reconcile_uses_http_decorator_not_first_decorator_for_route_ids() -> None:
    source = Path("/tmp/project/decorators.py")
    text = """
def audit(fn):
    return fn

class User(BaseModel):
    @STREAM
    @GET("/users")
    def list(self):
        return []
"""
    source_index = index_source(source, text)

    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.decorators:User": MetadataModel(
                name="User",
                module="project.decorators",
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
                owner_id="project.decorators:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )

    reconciled = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.decorators",
    )
    assert reconciled.endpoints[0].metadata is not None
    assert reconciled.endpoints[0].metadata_id == "User:GET:/users"


def test_reconcile_rejects_stale_method_with_matching_transport() -> None:
    source = Path("/tmp/project/renamed.py")
    source_index = index_source(
        source,
        """
class User(BaseModel):
    @GET("/users")
    def current_name(self):
        return []
""",
    )
    metadata_snapshot = MetadataSnapshot(
        config={},
        models={
            "project.renamed:User": MetadataModel(
                name="User",
                module="project.renamed",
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
                method_name="stale_name",
                authored_route="users",
                owner_id="project.renamed:User",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )

    reconciled = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.renamed",
    )

    assert reconciled.endpoints[0].metadata is None
    assert reconciled.unmatched_metadata_routes == ("User:GET:/users",)


def test_reconcile_attaches_plugin_and_stack_metadata_from_artifacts_and_reports_unmatched_stacks() -> (
    None
):
    source = Path("/tmp/project/plugins.py")
    text = """
from stackemic import Stack, BaseModel

class AuditPlugin:
    name = "audit"
    foo: int

class User(Stack(BaseModel, plugins=[AuditPlugin(foo=1)])):
    pass

class Order(Stack(BaseModel)):
    pass
"""
    source_index = index_source(source, text)

    metadata_snapshot = MetadataSnapshot(
        config={"plugins": {"AuditPlugin": {"enabled": True}}},
        models={
            "project.plugins:User": MetadataModel(
                name="User",
                module="project.plugins",
                tablename="users",
                route_base="users",
                fields=(),
            ),
            "project.plugins:Order": MetadataModel(
                name="Order",
                module="project.plugins",
                tablename="orders",
                route_base="orders",
                fields=(),
            ),
            "project.plugins:Ghost": MetadataModel(
                name="Ghost",
                module="project.plugins",
                tablename="ghosts",
                route_base="ghosts",
                fields=(),
            ),
        },
        routes=(),
        stacks={
            "User": MetadataStack(
                name="User",
                primary="project.plugins:User",
                models=("project.plugins:User",),
                plugins=("AuditPlugin",),
            ),
            "Ghost": MetadataStack(
                name="Ghost",
                primary="project.plugins:Ghost",
                models=("project.plugins:Ghost",),
                plugins=("OtherPlugin",),
            ),
        },
        source=MetadataSource(),
        artifacts=MetadataArtifacts(
            stacks={
                "AuditPlugin": {"name": "AuditPlugin", "enabled": True, "kind": "plugin"},
            }
        ),
    )

    reconciled = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.plugins",
    )
    assert reconciled.plugins[0].metadata is not None
    assert reconciled.unmatched_metadata_stacks == ("Ghost",)
