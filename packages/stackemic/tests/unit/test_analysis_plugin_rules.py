from pathlib import Path

import pytest
from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataSnapshot,
    MetadataSource,
    MetadataStack,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_plugin import check_plugin_calls
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """\
from stackemic import Model

class MyPlugin(Model):
    name = "my"

    value: int
    option: str

class User(Model):
    name: str

cfg = MyPlugin(foo=1)
"""


def test_plugin_rules_require_options() -> None:
    facts = index_source(Path("/tmp/p.py"), SOURCE)
    diags = check_plugin_calls(reconcile_source_metadata(facts, None))
    codes = {d.code for d in diags}
    assert "STACKEMIC_PLUGIN_OPTION_UNKNOWN" in codes


def test_import_only_plugin_symbol_is_not_plugin_usage() -> None:
    source = """
from stackemic import BaseModel, Stack
from stackemic.plugins.timestamps import Timestamps

class User(BaseModel):
    name: str

app = Stack(User, plugins=[Timestamps()])
"""

    facts = index_source(Path("/tmp/import_only_plugin.py"), source)
    metadata = MetadataSnapshot(
        config={},
        models={},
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
    diags = check_plugin_calls(
        reconcile_source_metadata(facts, metadata, source_module="project.main")
    )

    assert "STACKEMIC_METADATA_PLUGIN_MISSING" not in {item.code for item in diags}


def test_runtime_plugin_diagnostics_attach_only_to_matching_source_usage() -> None:
    source = """
from stackemic import BaseModel, GET
from stackemic.plugins.caching import cached

class User(BaseModel):
    @GET("")
    @cached()
    def list(self):
        return []
"""
    facts = index_source(Path("/tmp/project/main.py"), source)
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
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(
            runtime_topology={
                "plugin_diagnostics": [
                    {
                        "code": "STACKEMIC_PLUGIN_INACTIVE",
                        "plugin": "cache",
                        "scope": "stack_user",
                        "status": "disabled",
                        "reason": "explicit disable",
                        "locations": ["project.main:User.list", "project.main:Missing.list"],
                        "behavior": "cache is bypassed",
                        "remedy": "Pass an initialized cache plugin object.",
                    }
                ]
            }
        ),
    )
    document = reconcile_source_metadata(
        facts,
        metadata,
        source_module="project.main",
    )

    diagnostics = run_all_rules(document)
    runtime = [item for item in diagnostics if item.code == "STACKEMIC_PLUGIN_INACTIVE"]

    assert len(runtime) == 1
    assert runtime[0].range.start_line == 8
    assert runtime[0].source == "stackemic-runtime"


def test_a_plugin_class_without_a_call_is_checked_for_its_required_options() -> None:
    source = SOURCE.replace("cfg = MyPlugin(foo=1)", "Users = Stack(User, plugins=[MyPlugin])")
    facts = index_source(Path("/tmp/p.py"), source)

    found = check_plugin_calls(reconcile_source_metadata(facts, None))

    assert {item.code for item in found} == {"STACKEMIC_PLUGIN_OPTION_REQUIRED"}
    line = source.splitlines()[found[0].range.start_line - 1]
    assert line[found[0].range.start_col : found[0].range.end_col] == "MyPlugin"


@pytest.mark.parametrize("entry", ["CollectorPlugin()", "CollectorPlugin"])
def test_unconfigured_app_plugin_is_reported_where_it_is_passed(entry: str) -> None:
    source = """
from stackemic import BaseModel, Stack, Stackemic
from vendor.plugins import CollectorPlugin

class User(Stack(BaseModel)):
    pass

api = Stackemic("shop", stacks=[User], plugins=[ENTRY])
""".replace("ENTRY", entry)
    metadata = MetadataSnapshot(
        config={},
        models={},
        routes=(),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(
            runtime_topology={
                "plugin_diagnostics": [
                    {
                        "code": "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED",
                        "plugin": "collector",
                        "scope": "app",
                        "status": "configuration-required",
                        "reason": "collector endpoint is not configured",
                        "locations": ["vendor.plugins:CollectorPlugin"],
                    }
                ]
            }
        ),
    )
    document = reconcile_source_metadata(
        index_source(Path("/tmp/project/main.py"), source), metadata, source_module="project.main"
    )

    (found,) = [
        item
        for item in run_all_rules(document)
        if item.code == "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED"
    ]
    line = source.splitlines()[found.range.start_line - 1]
    assert line[found.range.start_col : found.range.end_col] == "CollectorPlugin"


def test_served_stack_without_endpoints_is_not_reported_as_unserved() -> None:
    source = """
from stackemic import BaseModel, Stack

class Note(BaseModel):
    pass

class Notes(Stack(Note)):
    pass

class Drafts(Stack(Note)):
    pass
"""
    metadata = MetadataSnapshot(
        config={},
        models={
            "project.main:Note": MetadataModel(
                name="Note", module="project.main", tablename="notes", route_base="notes"
            )
        },
        routes=(),
        stacks={"stack_1:Notes": MetadataStack(name="Notes", primary="Note", plugins=())},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    document = reconcile_source_metadata(
        index_source(Path("/tmp/project/main.py"), source), metadata, source_module="project.main"
    )

    missing = [
        item.message
        for item in run_all_rules(document)
        if item.code == "STACKEMIC_METADATA_MODEL_MISSING"
    ]

    assert len(missing) == 1 and "Drafts" in missing[0]
