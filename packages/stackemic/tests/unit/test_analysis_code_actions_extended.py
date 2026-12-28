from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.code_actions import code_actions_for_diagnostic
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_method_contract import check_method_contracts
from stackemic.tooling.analysis.source_index import index_source
from stackemic.tooling.analysis.types import SourceRange, StackemicDiagnostic


def _analyze(source: str):
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    return analyzer.analyze_source(Path("/tmp/code_action.py"), source)


def test_add_missing_field_type_code_action() -> None:
    source = """from stackemic import BaseModel

class User(BaseModel):
    name = ""
"""
    result = _analyze(source)
    diag = next(d for d in result.diagnostics if d.code == "STACKEMIC_FIELD_TYPE_REQUIRED")
    actions = code_actions_for_diagnostic(result.source, source, diag)
    assert actions
    action = actions[0]
    assert action.title == "Add missing field type"
    assert action.edit.replacement_text == ": Any"
    assert action.edit.start_line == 4
    assert action.edit.start_col == diag.range.end_col


def test_remove_unknown_decorator_option_code_action() -> None:
    source = """from stackemic import BaseModel, GET

class User(BaseModel):
    @GET(we_dont_exist=True)
    def get(self):
        return "ok"
"""
    result = _analyze(source)
    (diag,) = [d for d in result.diagnostics if d.code == "STACKEMIC_DECORATOR_OPTION_UNKNOWN"]
    actions = code_actions_for_diagnostic(result.source, source, diag)
    assert len(actions) == 1
    assert actions[0].title == "Remove `we_dont_exist`"
    action = actions[0]
    line = source.splitlines()[diag.range.start_line - 1]
    assert line[diag.range.start_col : diag.range.end_col] == "we_dont_exist"
    assert "we_dont_exist=True" in line[action.edit.start_col : action.edit.end_col]


def test_replace_self_persistence_with_session_code_action() -> None:
    source = """from stackemic import BaseModel, GET

class User(BaseModel):
    @GET()
    def get(self):
        return self.query(User).all()
"""
    result = _analyze(source)
    diag = StackemicDiagnostic(
        code="STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN",
        message="should use Session proxy instead of self.query",
        severity="error",
        range=SourceRange(
            path=Path("/tmp/self_query.py"), start_line=6, start_col=15, end_line=6, end_col=26
        ),
    )
    actions = code_actions_for_diagnostic(result.source, source, diag)
    assert any(a.title == "Replace with Session usage" for a in actions)
    assert any(a.edit.replacement_text == "Session" for a in actions)


def test_external_parameter_diagnostics_have_no_quick_fix() -> None:
    source = """from stackemic import BaseModel, GET

class User(BaseModel):
    @GET()
    def list(self, request):
        return request
"""
    snapshot = MetadataSnapshot(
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
    )
    document = reconcile_source_metadata(index_source(Path("/tmp/external.py"), source), snapshot)
    diag = next(
        d
        for d in check_method_contracts(document)
        if d.code == "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED"
    )
    assert code_actions_for_diagnostic(document.source, source, diag) == []


def test_any_external_parameter_diagnostics_have_no_quick_fix() -> None:
    source = """from stackemic import BaseModel, GET

class User(BaseModel):
    @GET()
    def list(self, request: Any):
        return request
"""
    snapshot = MetadataSnapshot(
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
    )
    document = reconcile_source_metadata(
        index_source(Path("/tmp/any_external.py"), source), snapshot
    )
    diag = next(
        d
        for d in check_method_contracts(document)
        if d.code == "STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN"
    )
    assert code_actions_for_diagnostic(document.source, source, diag) == []


def test_aliased_any_external_parameter_cannot_bypass_diagnostic() -> None:
    source = """from typing import Any as Whatever
from stackemic import BaseModel, GET

class User(BaseModel):
    @GET()
    def list(self, request: Whatever):
        return request
"""
    snapshot = MetadataSnapshot(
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
    )
    document = reconcile_source_metadata(
        index_source(Path("/tmp/aliased_any_external.py"), source),
        snapshot,
    )

    diagnostics = check_method_contracts(document)
    assert any(
        diagnostic.code == "STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN"
        for diagnostic in diagnostics
    )
    assert all(
        diagnostic.code != "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED" for diagnostic in diagnostics
    )
