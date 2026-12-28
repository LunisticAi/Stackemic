"""The editor analysis reads the metadata that a real Stackemic application produces.

Hand-written metadata payloads cannot catch drift between the runtime config format
and the analyzer, so these tests build a real application, load its metadata through
the metadata worker in a project interpreter, and check what an editor shows.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.hovers import hover_for_position
from stackemic.tooling.analysis.inlay_hints import inlay_hints_for_result
from stackemic.tooling.analysis.semantic_tokens import semantic_tokens_for_result

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the project interpreter stand-in is a POSIX script"
)

APP_SOURCE = """from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column


class Item(Stack(BaseModel)):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)

    @POST
    def create(self, name) -> BaseModel:
        item = Item(name=name)
        Session.add(item)
        Session.commit()
        return item

    @GET("everything")
    def list_all(self) -> list[BaseModel]:
        return Session.query(Item).all()


class Tag(BaseModel):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(40), nullable=False)


class Tags(Stack(Tag)):
    @GET
    def popular(self) -> list[BaseModel]:
        return Session.query(Tag).all()


api = Stackemic(
    "contract-shop",
    stacks=[Item, Tags],
    database=SQLite("contract_shop.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    prefix="/api",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
"""


@pytest.fixture(scope="module")
def installed_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project = tmp_path_factory.mktemp("contract") / "shop"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\n"
        'name = "contract-shop"\n'
        'version = "0.1.0"\n\n'
        '[project.entry-points."stackemic.apps"]\n'
        'contract-shop = "stackemic.runtime.application_service.file_exports:application"\n',
        encoding="utf-8",
    )
    (project / "app.py").write_text(APP_SOURCE, encoding="utf-8")
    interpreter = project / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    pythonpath = os.pathsep.join(path for path in sys.path if path)
    interpreter.write_text(
        f'#!/bin/sh\nPYTHONPATH="{pythonpath}" exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    interpreter.chmod(0o755)
    return project


_ANALYSES: dict[Path, object] = {}


def _analysis(project: Path):
    if project not in _ANALYSES:
        analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=project, metadata_timeout_ms=60_000))
        path = project / "app.py"
        _ANALYSES[project] = analyzer.analyze_source(path, path.read_text(encoding="utf-8"))
    return _ANALYSES[project]


def _line(needle: str) -> int:
    return next(index for index, text in enumerate(APP_SOURCE.splitlines()) if needle in text)


# (line containing, label, placement). "end" is the end of the line; otherwise the hint
# follows the given text on that line.
EXPECTED_HINTS = [
    ("class Item(", "items · /api/items · 2 endpoints", "end"),
    ('__tablename__ = "items"', "+ created_at, updated_at", "end"),
    ("    id: Mapped[int]", "PK", "end"),
    ("    name: Mapped[str]", "required", "end"),
    ("    @POST", "/api/items/create", "end"),
    ("def create(", ": EndpointContext", "self"),
    ("def create(", ": str [body]", "name"),
    ("Session.add(item)", "insert items", "end"),
    ('@GET("everything")', "/api/items/everything", "end"),
    ("def list_all(", ": EndpointContext", "self"),
    ("Session.query(Item)", "select items", "end"),
    ("class Tag(", "tags · used by Tags", "end"),
    ("mapped_column(Integer, primary_key=True)", "PK", "end"),
    ("    label: Mapped[str]", "required", "end"),
    ("class Tags(", "over Tag · tags · /api/tags · 1 endpoint", "end"),
    ("    @GET\n", "/api/tags/popular", "end"),
    ("def popular(", ": EndpointContext", "self"),
    ("Session.query(Tag)", "select tags", "end"),
    ("api = Stackemic(", "contract-shop · 2 stacks · 3 routes", "end"),
    ("stacks=[Item, Tags]", "/api/items, /api/tags", "end"),
]


def _expected_position(needle: str, placement: str) -> tuple[int, int]:
    lines = APP_SOURCE.splitlines()
    if needle.endswith("\n"):
        line = next(
            index
            for index, text in enumerate(lines)
            if text == needle.removesuffix("\n") and index > _line("class Tags(")
        )
    else:
        line = _line(needle)
    text = lines[line]
    if placement == "end":
        return line, len(text.encode("utf-8"))
    start = text.index(f"{placement}") if placement == "self" else text.index(f", {placement}") + 2
    return line, len(text[: start + len(placement)].encode("utf-8"))


def test_real_application_metadata_resolves_every_endpoint(installed_project: Path) -> None:
    result = _analysis(installed_project)

    metadata_codes = [
        diagnostic.code
        for diagnostic in result.diagnostics
        if diagnostic.code.startswith("STACKEMIC_METADATA")
    ]
    assert metadata_codes == []
    routes = {endpoint.method_name: endpoint.metadata_id for endpoint in result.document.endpoints}
    assert set(routes) == {"create", "list_all", "popular"}
    assert all(routes.values()), routes


def test_real_application_shows_the_graph_as_placed_hints(installed_project: Path) -> None:
    result = _analysis(installed_project)

    hints = sorted(
        (hint.line, hint.character, hint.label)
        for hint in inlay_hints_for_result(result.document, APP_SOURCE)
    )
    expected = sorted(
        (*_expected_position(needle, placement), label)
        for needle, label, placement in EXPECTED_HINTS
    )
    assert hints == expected


def test_real_application_hovers_show_the_graph(installed_project: Path) -> None:
    result = _analysis(installed_project)
    lines = APP_SOURCE.splitlines()

    def hover_at(needle: str, word: str) -> str:
        line = _line(needle)
        character = lines[line].index(word) + 1
        hover = hover_for_position(result.document, line, character)
        assert hover is not None, needle
        return hover["contents"]["value"]

    endpoint = hover_at("def create(", "create")
    assert endpoint.startswith("### `POST /api/items/create`")
    assert "`name` (body, `str`, required)" in endpoint
    assert "unresolved" not in endpoint

    stack = hover_at("class Item(", "Item")
    assert stack.startswith("### Stack `Item`")
    assert "Table `items` · route base `/api/items`" in stack
    assert "- `POST /api/items/create` → `create(name)`" in stack
    assert "- `GET /api/items/everything` → `list_all()`" in stack
    assert "`created_at`, `updated_at` (generated)" in stack

    over = hover_at("class Tags(", "Tags")
    assert over.startswith("### Stack `Tags`")
    assert "Stack over `Tag` (table `tags`)" in over

    field = hover_at("    name: Mapped[str]", "name")
    assert field.startswith("### Field `Item.name`")
    assert "Column `String(120)` · not null · type `str`" in field

    app = hover_at("api = Stackemic(", "Stackemic")
    assert app.startswith("### App `contract-shop`")
    assert "- `Item`: table `items`, 2 routes" in app
    assert "- `Tags`: table `tags` (over `Tag`), 1 route" in app


def test_real_application_tokens_carry_the_metadata_modifier(installed_project: Path) -> None:
    result = _analysis(installed_project)
    source_lines = (installed_project / "app.py").read_text(encoding="utf-8").splitlines()

    modifiers = {}
    for token in semantic_tokens_for_result(result.document):
        line = source_lines[token.range.start_line - 1].encode("utf-8")
        text = line[token.range.start_col : token.range.end_col].decode("utf-8")
        modifiers[text] = token.modifiers
    for name in ("Item", "create", "list_all", "Tags", "popular"):
        assert "metadata" in modifiers[name], (name, modifiers[name])


def test_real_application_has_no_error_diagnostics(installed_project: Path) -> None:
    result = _analysis(installed_project)

    errors = [
        (diagnostic.code, diagnostic.message)
        for diagnostic in result.diagnostics
        if diagnostic.severity == "error"
    ]
    assert errors == []
