from pathlib import Path

from stackemic.tooling.analysis.code_actions import code_actions_for_diagnostic
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_method_contract import check_method_contracts
from stackemic.tooling.analysis.source_index import index_source


def test_code_actions_created_for_diagnostics() -> None:
    source = """\
from stackemic import Model, GET

class User(Model):
    @GET()
    def list(name: int):
        pass
"""
    facts = index_source(Path("/tmp/actions.py"), source)
    document = reconcile_source_metadata(
        facts,
        MetadataSnapshot(
            config={},
            models={
                "User": MetadataModel(
                    name="User",
                    tablename="users",
                    route_base="users",
                    fields=(),
                )
            },
            routes=(
                MetadataRoute(
                    id="User:GET:/list",
                    owner="User",
                    path="/list",
                    http_method="GET",
                    method_name="list",
                ),
            ),
            stacks={},
            source=MetadataSource(),
            artifacts=MetadataArtifacts(),
        ),
    )
    diag = next(
        d for d in check_method_contracts(document) if d.code == "STACKEMIC_ENDPOINT_SELF_REQUIRED"
    )
    actions = code_actions_for_diagnostic(facts, source, diag)
    assert actions
    assert actions[0].title == "Add `self`"
    assert actions[0].edit.start_line == 5
    assert actions[0].edit.start_col == 13


def test_compatible_field_annotation_has_no_diagnostic_or_removal_action() -> None:
    source = """\
from stackemic import Model, GET

class User(Model):
    name: str

    @GET()
    def get(self, name: str):
        pass
"""
    facts = index_source(Path("/tmp/actions2.py"), source)
    document = reconcile_source_metadata(
        facts,
        MetadataSnapshot(
            config={},
            models={
                "User": MetadataModel(
                    name="User",
                    tablename="users",
                    route_base="users",
                    fields=(MetadataField(name="name", type="str"),),
                )
            },
            routes=(
                MetadataRoute(
                    id="User:GET:/get",
                    owner="User",
                    path="/get",
                    http_method="GET",
                    method_name="get",
                ),
            ),
            stacks={},
            source=MetadataSource(),
            artifacts=MetadataArtifacts(),
        ),
    )
    diagnostics = check_method_contracts(document)
    assert all(d.code != "STACKEMIC_FIELD_PARAM_SHOULD_BE_UNTYPED" for d in diagnostics)
    assert all(d.code != "STACKEMIC_FIELD_PARAM_TYPE_MISMATCH" for d in diagnostics)


def test_incompatible_field_annotation_has_precise_error_and_no_unsafe_quick_fix() -> None:
    source = """\
from stackemic import Model, GET

class User(Model):
    name: str

    @GET()
    def get(self, name: int):
        pass
"""
    facts = index_source(Path("/tmp/actions3.py"), source)
    document = reconcile_source_metadata(
        facts,
        MetadataSnapshot(
            config={},
            models={
                "User": MetadataModel(
                    name="User",
                    tablename="users",
                    route_base="users",
                    fields=(MetadataField(name="name", type="str"),),
                )
            },
            routes=(
                MetadataRoute(
                    id="User:GET:/get",
                    owner="User",
                    path="/get",
                    http_method="GET",
                    method_name="get",
                ),
            ),
            stacks={},
            source=MetadataSource(),
            artifacts=MetadataArtifacts(),
        ),
    )
    diag = next(
        d
        for d in check_method_contracts(document)
        if d.code == "STACKEMIC_FIELD_PARAM_TYPE_MISMATCH"
    )
    assert "'name'" in diag.message
    assert "expected 'str'" in diag.message
    assert "authored 'int'" in diag.message
    assert code_actions_for_diagnostic(facts, source, diag) == []
