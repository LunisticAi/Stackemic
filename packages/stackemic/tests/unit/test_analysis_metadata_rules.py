from pathlib import Path

from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
    MetadataStack,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source


def _run_rule_diagnostics(source: str, metadata_snapshot: MetadataSnapshot):
    source_index = index_source(Path("/tmp/project/main.py"), source)
    document = reconcile_source_metadata(
        source_index,
        metadata_snapshot,
        source_module="project.main",
    )
    return run_all_rules(document)


def _run_rules(source: str, metadata_snapshot: MetadataSnapshot):
    return {d.code for d in _run_rule_diagnostics(source, metadata_snapshot)}


def test_model_metadata_mismatch_rules() -> None:
    source = """
from stackemic import Model, GET

class User(Model):
    @GET()
    def get(self):
        return []

    id: int
    name: str
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:User": MetadataModel(
                name="User",
                tablename="users",
                route_base="users",
                fields=(MetadataField(name="id", type="int"),),
                module="project.main",
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    # name field is missing from metadata and name doesn't match metadata source model fields
    codes = _run_rules(source, metadata)
    assert "STACKEMIC_METADATA_FIELD_MISSING" in codes


def test_generated_model_and_route_gaps_are_reported() -> None:
    source = """
from stackemic import Model, GET

class Profile(Model):
    id: int
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:Profile": MetadataModel(
                name="Profile",
                module="project.main",
                tablename="profiles",
                route_base="profiles",
                fields=(
                    MetadataField(name="id", type="int"),
                    MetadataField(name="email", type="str"),
                ),
            ),
            "project.main:User": MetadataModel(
                name="User",
                module="project.main",
                tablename="users",
                route_base="users",
            ),
        },
        routes=(
            MetadataRoute(
                id="User:list",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="project.main:User",
            ),
            MetadataRoute(
                id="Profile:get",
                owner="Profile",
                path="/profiles",
                http_method="GET",
                method_name="get",
                authored_route="",
                owner_id="project.main:Profile",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    codes = _run_rules(source, metadata)
    assert "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE" in codes
    assert "STACKEMIC_METADATA_GENERATED_FIELD_MISSING" not in codes
    assert "STACKEMIC_ROUTE_MISSING_IN_SOURCE" in codes


def test_explicit_policy_health_and_client_contract_mismatches() -> None:
    source = """
from stackemic import Model, GET

class User(Model):
    id: int

    @GET("/users/{id}", policies=["auth"], health="disabled")
    def list(self, id: int):
        return id
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:User": MetadataModel(
                name="User",
                module="project.main",
                tablename="users",
                route_base="users",
            )
        },
        routes=(
            MetadataRoute(
                id="User:get",
                owner="User",
                path="/users/{id}",
                http_method="GET",
                method_name="list",
                authored_route="users/{id}",
                owner_id="project.main:User",
                options={"policies": ["admin"], "health": "enabled"},
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(
            client={
                "operations": {
                    "other": {"id": "Other:op"},
                }
            }
        ),
    )
    codes = _run_rules(source, metadata)
    assert "STACKEMIC_ROUTE_POLICY_MISMATCH" in codes
    assert "STACKEMIC_ROUTE_HEALTH_MISMATCH" in codes
    assert "STACKEMIC_ROUTE_CLIENT_OPERATION_MISSING" in codes


def test_endpoint_route_missing_from_metadata_and_option_mismatch() -> None:
    source = """
from stackemic import Model, GET

class User(Model):
    id: int

    @GET("/users/{user_id}", rate_limit="10/min")
    def get(self, user_id: int):
        return user_id
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:User": MetadataModel(
                name="User",
                module="project.main",
                tablename="users",
                route_base="users",
            )
        },
        routes=(
            MetadataRoute(
                id="User:get",
                owner="User",
                path="/users/{user_id}",
                http_method="GET",
                method_name="get",
                authored_route="users/{user_id}",
                owner_id="project.main:User",
                options={"rate_limit": "1/min"},
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(
            client={
                "operations": {
                    "User:get": {"id": "User:get"},
                }
            }
        ),
    )
    source_index = index_source(Path("/tmp/project/main.py"), source)
    document = reconcile_source_metadata(
        source_index,
        metadata,
        source_module="project.main",
    )
    codes = {d.code for d in run_all_rules(document)}
    assert "STACKEMIC_ROUTE_OPTION_MISMATCH" in codes


def test_generated_default_options_do_not_conflict_with_omitted_source_options() -> None:
    source = """
from stackemic import Model, GET

class User(Model):
    @GET("/users")
    def list(self):
        return []
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:User": MetadataModel(
                name="User",
                module="project.main",
                tablename="users",
                route_base="users",
            )
        },
        routes=(
            MetadataRoute(
                id="User:list",
                owner="User",
                path="/users",
                http_method="GET",
                method_name="list",
                authored_route="users",
                owner_id="project.main:User",
                options={
                    "stream": False,
                    "is_async": False,
                    "bulk": False,
                    "batch": False,
                    "validation": False,
                    "cache_ttl": None,
                    "rate_limit": None,
                    "permissions": [],
                },
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )

    assert "STACKEMIC_ROUTE_OPTION_MISMATCH" not in _run_rules(
        source,
        metadata,
    )


def test_plugin_contribution_missing_from_generated_metadata_is_not_an_error() -> None:
    source = """
from stackemic import BaseModel, Stack
from stackemic.plugins.timestamps import Timestamps

class User(BaseModel):
    id: int

app = Stack(User, plugins=[Timestamps()])
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:User": MetadataModel(
                name="User",
                module="project.main",
                tablename="users",
                route_base="users",
            )
        },
        routes=(),
        stacks={
            "app": MetadataStack(
                name="app",
                primary="project.main:User",
                plugins=("Other",),
            )
        },
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    codes = _run_rules(source, metadata)
    assert "STACKEMIC_METADATA_PLUGIN_MISSING" not in codes


def _route_path_messages(metadata_path: str) -> list[str]:
    source = """
from stackemic import BaseModel, GET

class Profile(BaseModel):
    @GET
    def recent(self):
        return []
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:Profile": MetadataModel(
                name="Profile",
                module="project.main",
                tablename="profiles",
                route_base="profiles",
            ),
        },
        routes=(
            MetadataRoute(
                id="scope:Profile:recent:GET",
                owner="Profile",
                path=metadata_path,
                http_method="GET",
                method_name="recent",
                authored_route=None,
                owner_id="project.main:Profile",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    return [
        diagnostic.message
        for diagnostic in _run_rule_diagnostics(source, metadata)
        if diagnostic.code == "STACKEMIC_ROUTE_PATH_MISMATCH"
    ]


def test_runtime_route_without_authored_route_matches_its_full_path() -> None:
    assert _route_path_messages("/api/profiles/recent") == []


def test_runtime_route_with_another_full_path_is_a_mismatch() -> None:
    messages = _route_path_messages("/api/profiles/latest")
    assert len(messages) == 1
    assert "/api/profiles/latest" in messages[0]
