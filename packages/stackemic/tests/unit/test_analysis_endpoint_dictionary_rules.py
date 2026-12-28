from pathlib import Path

from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_endpoint_dictionary import check_endpoint_dictionaries
from stackemic.tooling.analysis.source_index import index_source


def _document(code: str):
    source_index = index_source(Path("/tmp/source.py"), code)
    snapshot = MetadataSnapshot(
        config={},
        models={},
        routes=(),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    return reconcile_source_metadata(source_index, snapshot, source_module="source")


def test_unknown_key_is_reported_for_each_layer() -> None:
    document = _document(
        """
api.typer.application(
    endpoints={"Task.list": {"command": "x", "bogus": 1}},
    common={"Task.list": {"summary": "s", "typo": 1}},
    extend={"Task.list": {"tool": True}},
)
"""
    )
    diagnostics = check_endpoint_dictionaries(document)
    unknown = sorted(
        d.message for d in diagnostics if d.code == "STACKEMIC_ENDPOINT_DICT_UNKNOWN_KEY"
    )
    assert unknown == [
        "Unknown endpoint option 'bogus'.",
        "Unknown endpoint option 'tool'.",
        "Unknown endpoint option 'typo'.",
    ]
    assert all(d.severity == "error" for d in diagnostics)


def test_native_key_inside_common_is_reported() -> None:
    document = _document(
        """
api.fastmcp.server(
    "tools",
    ["Task.list"],
    common={"Task.list": {"name": "a", "tool": True, "command": "x"}},
    extend={"Task.list": {"tool": True}},
)
"""
    )
    diagnostics = check_endpoint_dictionaries(document)
    assert sorted(d.message.split("'")[1] for d in diagnostics) == ["command", "tool"]
    assert {d.code for d in diagnostics} == {"STACKEMIC_ENDPOINT_DICT_NATIVE_IN_COMMON"}
    assert {d.code for d in run_all_rules(document)} >= {"STACKEMIC_ENDPOINT_DICT_NATIVE_IN_COMMON"}


def test_non_literal_dictionaries_produce_no_diagnostic() -> None:
    document = _document(
        """
shared = {"Task.list": {"bogus": 1}}
api.typer.application(common=shared, extend={**shared}, endpoints=["Task.list"])
other.application(common={"Task.list": {"bogus": 1}})
"""
    )
    assert check_endpoint_dictionaries(document) == []
