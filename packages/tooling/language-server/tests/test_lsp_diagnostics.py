from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer, RepositoryAnalyzer
from stackemic.tooling.analysis.code_actions import route_actions_for_source
from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataDiagnostic,
    MetadataModel,
    MetadataSnapshot,
    MetadataSource,
    MetadataStack,
)
from stackemic_lsp.features.diagnostics import register_diagnostic_handlers
from stackemic_lsp.workspace import WorkspaceState


def test_lsp_workspace_emits_diagnostic_for_missing_self(tmp_path: Path) -> None:
    source_path = tmp_path / "x.py"
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path))
    ws = WorkspaceState(tmp_path, analyzer=analyzer)
    source = """from stackemic import Model, GET

class User(Model):
    @GET()
    def list(name):
        pass
"""
    source_path.write_text(source, encoding="utf-8")
    result = ws.open_document(source_path.as_uri(), source)
    assert result.source.path == source_path
    assert any(d.code == "STACKEMIC_ENDPOINT_SELF_REQUIRED" for d in result.diagnostics)
    assert not any(d.code == "STACKEMIC_METADATA_SOURCE_MISSING" for d in result.diagnostics)


def test_lsp_workspace_reports_a_reserved_route_name(tmp_path: Path) -> None:
    source_path = tmp_path / "x.py"
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path))
    ws = WorkspaceState(tmp_path, analyzer=analyzer)
    source = """from stackemic import Model, watch

class Feed(Model):
    @watch("a.json")
    def get(self):
        return 1
"""
    source_path.write_text(source, encoding="utf-8")
    result = ws.open_document(source_path.as_uri(), source)
    assert any(d.code == "STACKEMIC_RESERVED_ROUTE_NAME" for d in result.diagnostics)


def test_lsp_workspace_reports_manual_session_wiring_in_a_private_method(tmp_path: Path) -> None:
    source_path = tmp_path / "x.py"
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path))
    ws = WorkspaceState(tmp_path, analyzer=analyzer)
    source = """from stackemic import Model, Session

class Feed(Model):
    def helper(self) -> None:
        Session.use(db)
"""
    source_path.write_text(source, encoding="utf-8")
    result = ws.open_document(source_path.as_uri(), source)
    assert any(d.code == "STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN" for d in result.diagnostics)


def test_lsp_workspace_emits_diagnostic_for_unknown_endpoint_dictionary_key(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "app.py"
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path))
    ws = WorkspaceState(tmp_path, analyzer=analyzer)
    source = """api.typer.application(
    common={"Task.list": {"summary": "s", "tool": True}},
    extend={"Task.list": {"bogus": 1}},
)
"""
    source_path.write_text(source, encoding="utf-8")
    result = ws.open_document(source_path.as_uri(), source)
    codes = {d.code for d in result.diagnostics}
    assert "STACKEMIC_ENDPOINT_DICT_UNKNOWN_KEY" in codes
    assert "STACKEMIC_ENDPOINT_DICT_NATIVE_IN_COMMON" in codes


def test_lsp_workspace_reports_an_explicit_metadata_source_failure(tmp_path: Path) -> None:
    class MissingMetadataResolver:
        def resolve(self) -> MetadataResolveResult:
            return MetadataResolveResult(
                status="unavailable",
                diagnostics=(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_SOURCE_MISSING",
                        message="configured metadata module could not be loaded",
                    ),
                ),
                metadata=None,
                provenance="module",
            )

    source_path = tmp_path / "models.py"
    source = (
        "from stackemic import BaseModel, Stackemic\n\nclass User(BaseModel):\n    name: str\n\n"
        'api = Stackemic("shop", stacks=[User])\n'
    )
    source_path.write_text(source, encoding="utf-8")
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path, metadata_module="app"),
        resolver=MissingMetadataResolver(),
    )

    result = WorkspaceState(tmp_path, analyzer=analyzer).open_document(
        source_path.as_uri(),
        source,
    )

    (failure,) = [d for d in result.diagnostics if d.code == "STACKEMIC_METADATA_SOURCE_MISSING"]
    assert (failure.range.start_line, failure.range.start_col) == (6, 6)


def test_lsp_does_not_require_authored_plugin_call_in_active_metadata(tmp_path: Path) -> None:
    class Resolver:
        def resolve(self) -> MetadataResolveResult:
            return MetadataResolveResult(
                status="valid",
                diagnostics=(),
                metadata=MetadataSnapshot(
                    config={},
                    models={},
                    routes=(),
                    stacks={
                        "app": MetadataStack(
                            name="app",
                            primary="models:User",
                            plugins=("Other",),
                        )
                    },
                    source=MetadataSource(),
                    artifacts=MetadataArtifacts(),
                ),
                provenance="module",
            )

    source_path = tmp_path / "models.py"
    source = """from stackemic import BaseModel, Stack
from stackemic.plugins.timestamps import Timestamps

class User(BaseModel):
    name: str

app = Stack(User, plugins=[Timestamps()])
"""
    source_path.write_text(source, encoding="utf-8")
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path, metadata_module="app"),
        resolver=Resolver(),
    )

    result = WorkspaceState(tmp_path, analyzer=analyzer).open_document(
        source_path.as_uri(),
        source,
    )

    assert not any(d.code == "STACKEMIC_METADATA_PLUGIN_MISSING" for d in result.diagnostics)


def test_lsp_projects_matching_runtime_plugin_diagnostic(tmp_path: Path) -> None:
    class Resolver:
        def resolve(self) -> MetadataResolveResult:
            return MetadataResolveResult(
                status="valid",
                diagnostics=(),
                metadata=MetadataSnapshot(
                    config={},
                    models={
                        "models:User": MetadataModel(
                            name="User",
                            module="models",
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
                                    "locations": ["models:User.list"],
                                    "behavior": "cache is bypassed",
                                    "remedy": "Pass an initialized cache plugin object.",
                                }
                            ]
                        }
                    ),
                ),
                provenance="module",
            )

    source_path = tmp_path / "models.py"
    source = """from stackemic import BaseModel, GET
from stackemic.plugins.caching import cached

class User(BaseModel):
    @GET("")
    @cached()
    def list(self):
        return []
"""
    source_path.write_text(source, encoding="utf-8")
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path, metadata_module="app"),
        resolver=Resolver(),
    )

    result = WorkspaceState(tmp_path, analyzer=analyzer).open_document(
        source_path.as_uri(),
        source,
    )

    runtime = [item for item in result.diagnostics if item.code == "STACKEMIC_PLUGIN_INACTIVE"]
    assert len(runtime) == 1
    assert runtime[0].severity == "warning"


def test_route_actions_for_source_is_route_only() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    ws = WorkspaceState(Path("."), analyzer=analyzer)
    source = """from stackemic import Model, GET

class User(Model):
    @GET()
    def list(name: int):
        pass
"""
    result = ws.open_document("file:///tmp/x.py", source)
    assert result.document is not None
    actions = route_actions_for_source(result.document.source, source, list(result.diagnostics))
    assert actions == []


def test_parse_error_produces_stackemic_parse_error_diagnostic() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    ws = WorkspaceState(Path("."), analyzer=analyzer)
    source = """from stackemic import Model

class User(Model):
    @GET()
    def list(name:
        pass
    """
    result = ws.open_document("/tmp/parse_error.py", source)
    assert result.source.path == Path("/tmp/parse_error.py")
    assert any(d.code == "STACKEMIC_PARSE_ERROR" for d in result.diagnostics)


def test_close_document_clears_workspace_cache() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    ws = WorkspaceState(Path("."), analyzer=analyzer)
    ws.open_document(
        "file:///tmp/close.py", "from stackemic import Model\n\nclass User(Model):\n    name: str\n"
    )
    assert "file:///tmp/close.py" in ws.documents
    assert "file:///tmp/close.py" in ws.analyses
    ws.close_document("file:///tmp/close.py")
    assert "file:///tmp/close.py" not in ws.documents
    assert "file:///tmp/close.py" not in ws.analyses


def test_full_document_changes_preserve_crlf_unicode_and_final_newline() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    ws = WorkspaceState(Path("."), analyzer=analyzer)
    uri = "file:///tmp/edit.py"
    ws.open_document(uri, "# old\n", version=1)
    expected = "# 🦄\r\nvalue = 'café'\r\n"

    result = ws.change_document(uri, expected, version=2)

    assert result is not None
    assert ws.documents[uri] == expected
    assert ws.document_versions[uri] == 2


def test_stale_full_document_change_is_ignored() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    ws = WorkspaceState(Path("."), analyzer=analyzer)
    uri = "file:///tmp/edit.py"
    original = ws.open_document(uri, "value = 2\n", version=2)

    result = ws.change_document(uri, "value = 1\n", version=1)

    assert result is None
    assert ws.documents[uri] == "value = 2\n"
    assert ws.analyses[uri] is original


def test_lsp_utf16_position_converts_to_python_utf8_byte_column() -> None:
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=Path(".")))
    ws = WorkspaceState(Path("."), analyzer=analyzer)
    uri = "file:///tmp/unicode.py"
    ws.open_document(uri, "🦄éname\n")

    assert ws.source_position(uri, 0, 3) == (0, 6)


def test_did_change_uses_final_full_snapshot_from_batched_changes(tmp_path: Path) -> None:
    from types import SimpleNamespace

    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path))
    ws = WorkspaceState(tmp_path, analyzer)
    uri = (tmp_path / "change.py").as_uri()
    ws.open_document(uri, "old\n", version=1)
    handlers: dict[str, object] = {}

    class Server:
        def feature(self, name: str):
            def register(handler: object) -> object:
                handlers[name] = handler
                return handler

            return register

        def text_document_publish_diagnostics(self, payload: object) -> None:
            pass

    register_diagnostic_handlers(Server(), ws)
    handlers["textDocument/didChange"](
        SimpleNamespace(
            text_document=SimpleNamespace(uri=uri, version=2),
            content_changes=[
                SimpleNamespace(text="intermediate\r\n"),
                SimpleNamespace(text="🦄 final\r\n"),
            ],
        )
    )

    assert ws.documents[uri] == "🦄 final\r\n"


def test_lsp_workspace_selects_metadata_per_plugin_owned_application(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    plugin_root = worktree / "plugin"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    plugin_root.mkdir()
    (plugin_root / "plugin.json").write_text(
        '{"stackemic_orbit":{"module":"plugin.app","symbol":"orbit"}}',
        encoding="utf-8",
    )
    host_path = worktree / "host.py"
    plugin_path = plugin_root / "models.py"

    class Resolver:
        def __init__(self, config: AnalyzerConfig) -> None:
            self.config = config

        def resolve(self) -> MetadataResolveResult:
            is_plugin = self.config.project_root == plugin_root
            name = "PluginRun" if is_plugin else "Host"
            module = "models" if is_plugin else "host"
            snapshot = MetadataSnapshot(
                config={},
                models={
                    f"{module}:{name}": MetadataModel(
                        name=name,
                        module=module,
                        tablename=name.lower(),
                        route_base=name.lower(),
                    )
                },
                routes=(),
                stacks={},
                source=MetadataSource(
                    module=self.config.metadata_module,
                    symbol=self.config.metadata_symbol,
                ),
                artifacts=MetadataArtifacts(),
            )
            return MetadataResolveResult(
                status="valid",
                diagnostics=(),
                metadata=snapshot,
                provenance="module",
            )

    analyzer = RepositoryAnalyzer(
        AnalyzerConfig(project_root=worktree, metadata_module="host.app"),
        resolver_factory=Resolver,
    )
    workspace = WorkspaceState(worktree, analyzer=analyzer)
    host = workspace.open_document(
        host_path.as_uri(),
        "from stackemic import BaseModel, Stack\n\nclass Host(Stack(BaseModel)):\n    pass\n",
    )
    plugin = workspace.open_document(
        plugin_path.as_uri(),
        "from stackemic import BaseModel, Stack\n\nclass PluginRun(Stack(BaseModel)):\n    pass\n",
    )

    assert host.metadata.source.module == "host.app"
    assert plugin.metadata.source.module == "plugin.app"


def test_untrusted_workspace_reports_workspace_untrusted(tmp_path: Path, monkeypatch) -> None:
    from stackemic.tooling import trust as trust_store

    monkeypatch.setattr(trust_store, "trust_file", lambda: tmp_path / "trust" / "trusted.json")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    source_path = tmp_path / "shop" / "main.py"
    source_path.parent.mkdir()
    # Graph problems appear on the `Stackemic(...)` call of a file.
    source = 'from stackemic import Stackemic\n\napp = Stackemic("shop")\n'
    source_path.write_text(source, encoding="utf-8")
    analyzer = RepositoryAnalyzer(
        AnalyzerConfig(project_root=tmp_path, metadata_module="shop.metadata")
    )
    ws = WorkspaceState(tmp_path, analyzer=analyzer)

    result = ws.open_document(source_path.as_uri(), source)

    assert any(d.code == "STACKEMIC_METADATA_WORKSPACE_UNTRUSTED" for d in result.diagnostics)
