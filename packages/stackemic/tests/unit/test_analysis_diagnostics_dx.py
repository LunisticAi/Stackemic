"""Editor diagnostics: severity by consequence, smallest ranges, clear messages, quick fixes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.code_actions import code_actions_for_diagnostic
from stackemic.tooling.analysis.diagnostic_policy import (
    POLICY,
    apply_policy,
    docs_url,
)
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.project import _differs_from_disk
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source

REPO_ROOT = Path(__file__).resolve().parents[4]
ANALYSIS = REPO_ROOT / "packages/stackemic/src/stackemic/tooling/analysis"
DOCS_TEMPLATE = REPO_ROOT / ".docsdoc/templates/user/06-capabilities/14-editor-diagnostics.mdx"

BROKEN = """from stackemic import BaseModel, GET, POST, Stack


class Mascots(Stack(BaseModel)):
    __tablename__ = "mascots"

    name: str

    @GET("{mascot_id}/frames")
    def frames(self) -> list[BaseModel]:
        return []

    @POST
    def create(name) -> BaseModel:
        return None

    @GET(route="everything")
    def everything(self) -> list[BaseModel]:
        return []
"""


def _broken():
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path("/tmp/broken")))
    return analyzer.analyze_source(Path("/tmp/broken/mascots.py"), BROKEN)


def _one(result, code: str):
    matches = [item for item in result.diagnostics if item.code == code]
    assert len(matches) == 1, [(item.code, item.message) for item in result.diagnostics]
    return matches[0]


def _text(diagnostic) -> str:
    line = BROKEN.splitlines()[diagnostic.range.start_line - 1].encode("utf-8")
    return line[diagnostic.range.start_col : diagnostic.range.end_col].decode("utf-8")


def _apply(text: str, action) -> str:
    edit = action.edit
    lines = text.splitlines(keepends=True)
    start = sum(len(line) for line in lines[: edit.start_line - 1]) + edit.start_col
    end = sum(len(line) for line in lines[: edit.end_line - 1]) + edit.end_col
    return text[:start] + edit.replacement_text + text[end:]


# Policy -----------------------------------------------------------------------------


def test_every_emitted_code_has_a_policy_and_a_docs_entry() -> None:
    emitted = set()
    for path in ANALYSIS.glob("*.py"):
        emitted.update(re.findall(r'"(STACKEMIC_[A-Z_]+)"', path.read_text(encoding="utf-8")))
    assert emitted <= set(POLICY), sorted(emitted - set(POLICY))
    docs = DOCS_TEMPLATE.read_text(encoding="utf-8")
    for code in POLICY:
        assert f"### `{code}`" in docs, code


def test_severity_follows_the_consequence() -> None:
    assert POLICY["STACKEMIC_ROUTE_PARAM_MISSING"].severity == "error"
    assert POLICY["STACKEMIC_ENDPOINT_SELF_REQUIRED"].severity == "error"
    assert POLICY["STACKEMIC_ROUTE_PATH_MISMATCH"].severity == "warning"
    assert POLICY["STACKEMIC_ROUTE_MISSING_IN_METADATA"].severity == "warning"
    assert POLICY["STACKEMIC_ENDPOINT_RETURN_TYPE_RECOMMENDED"].severity == "info"
    assert "STACKEMIC_METADATA_GENERATED_FIELD_MISSING" not in POLICY


def test_docs_urls_point_at_the_code_heading() -> None:
    assert docs_url("STACKEMIC_ROUTE_PARAM_MISSING").endswith(
        "14-editor-diagnostics.md#stackemic_route_param_missing"
    )


def test_docs_urls_name_a_page_that_the_repository_has() -> None:
    page = docs_url("STACKEMIC_ROUTE_PARAM_MISSING").split("/blob/main/", 1)[1].split("#", 1)[0]
    assert (REPO_ROOT / page).is_file(), page


# Ranges, messages, and quick fixes ----------------------------------------------------


def test_path_parameter_without_argument() -> None:
    result = _broken()
    diagnostic = _one(result, "STACKEMIC_ROUTE_PARAM_MISSING")

    assert diagnostic.severity == "error"
    assert _text(diagnostic) == "{mascot_id}"
    assert diagnostic.message == (
        "The path has {mascot_id}, but frames() has no mascot_id parameter."
    )
    (action,) = code_actions_for_diagnostic(result.source, BROKEN, diagnostic)
    assert action.title == "Add parameter `mascot_id: str`"
    assert "def frames(self, mascot_id: str) -> list[BaseModel]:" in _apply(BROKEN, action)


def test_missing_self() -> None:
    result = _broken()
    diagnostic = _one(result, "STACKEMIC_ENDPOINT_SELF_REQUIRED")

    assert _text(diagnostic) == "create"
    assert diagnostic.message == (
        "create() needs self as its first parameter: Stackemic passes the endpoint context there."
    )
    (action,) = code_actions_for_diagnostic(result.source, BROKEN, diagnostic)
    assert action.title == "Add `self`"
    assert "def create(self, name) -> BaseModel:" in _apply(BROKEN, action)


def test_unknown_http_decorator_option() -> None:
    result = _broken()
    diagnostic = _one(result, "STACKEMIC_DECORATOR_OPTION_UNKNOWN")

    assert diagnostic.severity == "error"
    assert _text(diagnostic) == "route"
    assert diagnostic.message.startswith(
        'GET has no option `route`. Pass the path first: @GET("everything").'
    )
    (action,) = code_actions_for_diagnostic(result.source, BROKEN, diagnostic)
    assert action.title == 'Change to `@GET("everything")`'
    assert '    @GET("everything")\n' in _apply(BROKEN, action)


def test_known_http_decorator_options_pass() -> None:
    source = BROKEN.replace('@GET(route="everything")', '@GET("everything", summary="All")')
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path("/tmp/broken")))
    result = analyzer.analyze_source(Path("/tmp/broken/mascots.py"), source)

    assert "STACKEMIC_DECORATOR_OPTION_UNKNOWN" not in {item.code for item in result.diagnostics}


# Drift with the loaded app -------------------------------------------------------------


DRIFT = """from stackemic import BaseModel, GET, Stack


class Users(Stack(BaseModel)):
    __tablename__ = "users"

    @GET("recent")
    def recent(self) -> list[BaseModel]:
        return []

    @GET
    def extra(self) -> list[BaseModel]:
        return []
"""


def _drift_document():
    metadata = MetadataSnapshot(
        config={},
        models={
            "shop.users:Users": MetadataModel(
                name="Users", module="shop.users", tablename="users", route_base="users"
            )
        },
        routes=(
            MetadataRoute(
                id="recent",
                owner="Users",
                path="/api/users/latest",
                http_method="GET",
                method_name="recent",
                owner_id="shop.users:Users",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    return reconcile_source_metadata(
        index_source(Path("/tmp/shop/users.py"), DRIFT), metadata, source_module="shop.users"
    )


def test_drift_is_a_warning_on_the_decorator() -> None:
    diagnostics = apply_policy(run_all_rules(_drift_document()), unsaved=False)
    by_code = {item.code: item for item in diagnostics}

    path = by_code["STACKEMIC_ROUTE_PATH_MISMATCH"]
    assert path.severity == "warning"
    assert (path.range.start_line, path.range.start_col, path.range.end_col) == (7, 5, 8)
    assert path.message == (
        "The app serves recent() at GET /api/users/latest, but the source says recent. "
        "Save to reload the graph; if it stays, check the decorator."
    )
    missing = by_code["STACKEMIC_ROUTE_MISSING_IN_METADATA"]
    assert missing.severity == "warning"
    assert (missing.range.start_line, missing.range.start_col) == (11, 5)
    assert "unresolved" not in missing.message and "metadata" not in missing.message


def test_drift_is_hidden_while_the_file_has_unsaved_changes() -> None:
    diagnostics = apply_policy(run_all_rules(_drift_document()), unsaved=True)

    assert not any(POLICY[item.code].category == "drift" for item in diagnostics)


def test_the_http_option_list_matches_the_decorator_signature() -> None:
    import inspect

    from stackemic.core.models.decorators import (
        HTTP_DECORATOR_OPTION_NAMES,
        _create_http_decorator,
    )

    parameters = inspect.signature(_create_http_decorator("GET")).parameters.values()
    keyword_only = {item.name for item in parameters if item.kind is item.KEYWORD_ONLY}
    assert set(HTTP_DECORATOR_OPTION_NAMES) == keyword_only


def test_a_stack_outside_the_app_points_to_stacks_and_can_be_added(tmp_path: Path) -> None:
    from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult

    (tmp_path / "app.py").write_text(
        "from stackemic import Stackemic\n"
        "from catalog import Items, Tags\n\n"
        'api = Stackemic("shop", stacks=[Items])\n',
        encoding="utf-8",
    )
    catalog = (
        "from stackemic import BaseModel, GET, Stack\n\n\n"
        "class Items(Stack(BaseModel)):\n"
        '    __tablename__ = "items"\n\n\n'
        "class Tags(Stack(BaseModel)):\n"
        '    __tablename__ = "tags"\n'
    )
    (tmp_path / "catalog.py").write_text(catalog, encoding="utf-8")
    snapshot = MetadataSnapshot(
        config={},
        models={
            "catalog:Items": MetadataModel(
                name="Items", module="catalog", tablename="items", route_base="items"
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(module="app", symbol="api"),
        artifacts=MetadataArtifacts(),
        application_id="shop",
        application_root=tmp_path.resolve(),
    )

    class Resolver:
        def resolve(self):
            return MetadataResolveResult(
                status="valid", diagnostics=(), metadata=snapshot, provenance="module"
            )

    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=Resolver())
    result = analyzer.analyze_file(tmp_path / "catalog.py")
    (missing,) = [d for d in result.diagnostics if d.code == "STACKEMIC_METADATA_MODEL_MISSING"]

    assert missing.message == (
        "The app does not serve Tags: it is not in stacks=[...] and no Stack in stacks=[...] uses it."
    )
    (related,) = missing.related
    assert related.path == (tmp_path / "app.py").resolve()
    assert (related.range.start_line, related.range.start_col) == (4, 37)
    assert related.message == "stacks=[...] of the app"

    (action,) = code_actions_for_diagnostic(result.source, catalog, missing)
    assert action.title == "Add `Tags` to `stacks`"
    assert action.edit.path == (tmp_path / "app.py").resolve()
    assert (action.edit.start_line, action.edit.start_col) == (4, 37)
    assert action.edit.replacement_text == ", Tags"


@pytest.mark.parametrize("content", [b"x = 1\r\ny = 2\r\n", b"x = 1\n", b"\xef\xbb\xbfx = 1\n"])
def test_a_saved_file_has_no_unsaved_changes(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "saved.py"
    path.write_bytes(content)

    assert not _differs_from_disk(path, content.decode("utf-8-sig"))
    assert _differs_from_disk(path, content.decode("utf-8-sig") + "z = 3\n")
