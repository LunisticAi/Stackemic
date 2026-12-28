"""LSP payloads for editor diagnostics, quick fixes, graph reload, and graph status."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.diagnostic_policy import docs_url
from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult
from stackemic.tooling.analysis.metadata_types import MetadataDiagnostic
from stackemic.tooling.analysis.types import (
    CodeAction,
    RelatedLocation,
    SourceRange,
    StackemicDiagnostic,
    TextEdit,
)
from stackemic_lsp.features.diagnostics import register_diagnostic_handlers
from stackemic_lsp.protocol import code_action_to_lsp, diagnostic_to_lsp
from stackemic_lsp.workspace import WorkspaceState


def _range(path: Path, line: int, start: int, end: int) -> SourceRange:
    return SourceRange(path=path, start_line=line, start_col=start, end_line=line, end_col=end)


def test_diagnostics_link_their_docs_and_related_places(tmp_path: Path) -> None:
    app = tmp_path / "app.py"
    diagnostic = StackemicDiagnostic(
        code="STACKEMIC_METADATA_MODEL_MISSING",
        message="The app does not serve Tags.",
        severity="warning",
        range=_range(tmp_path / "catalog.py", 4, 6, 10),
        related=(RelatedLocation(app, _range(app, 4, 37, 37), "stacks=[...] of the app"),),
    )

    payload = diagnostic_to_lsp(diagnostic, "")

    assert payload["codeDescription"] == {"href": docs_url(diagnostic.code)}
    assert payload["relatedInformation"] == [
        {
            "location": {
                "uri": app.as_uri(),
                "range": {
                    "start": {"line": 3, "character": 37},
                    "end": {"line": 3, "character": 37},
                },
            },
            "message": "stacks=[...] of the app",
        }
    ]
    assert "tags" not in payload


def test_removed_features_are_tagged_deprecated(tmp_path: Path) -> None:
    payload = diagnostic_to_lsp(
        StackemicDiagnostic(
            code="STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED",
            message="__model_plugins__ is removed",
            severity="error",
            range=_range(tmp_path / "a.py", 1, 0, 1),
        ),
        "",
    )
    assert payload["tags"] == [2]


def test_quick_fixes_edit_other_files_or_run_commands(tmp_path: Path) -> None:
    app = tmp_path / "app.py"
    edit_action = CodeAction(
        title="Add `Tags` to `stacks`",
        kind="quickfix",
        diagnostic_code="STACKEMIC_METADATA_MODEL_MISSING",
        edit=TextEdit(4, 37, 4, 37, ", Tags", path=app),
    )
    payload = code_action_to_lsp(edit_action, (tmp_path / "catalog.py").as_uri(), "")
    assert list(payload["edit"]["changes"]) == [app.as_uri()]
    assert payload["edit"]["changes"][app.as_uri()][0]["newText"] == ", Tags"

    command_action = CodeAction(
        title="Show the Stackemic output",
        kind="quickfix",
        diagnostic_code="STACKEMIC_METADATA_IMPORT_FAILED",
        edit=None,
        command="stackemic.showOutput",
    )
    payload = code_action_to_lsp(command_action, app.as_uri(), "")
    assert payload["command"] == {
        "title": "Show the Stackemic output",
        "command": "stackemic.showOutput",
    }
    assert "edit" not in payload


class _Resolver:
    def __init__(self) -> None:
        self.calls = 0

    def resolve(self) -> MetadataResolveResult:
        self.calls += 1
        return MetadataResolveResult(
            status="invalid",
            diagnostics=(
                MetadataDiagnostic(
                    code="STACKEMIC_METADATA_IMPORT_FAILED",
                    message="The app graph did not load: ModuleNotFoundError: payments",
                    severity="warning",
                ),
            ),
            metadata=None,
            provenance="module",
        )


class _Server:
    def __init__(self) -> None:
        self.handlers: dict[str, object] = {}
        self.published: list[str] = []
        self.notifications: list[tuple[str, object]] = []
        self.protocol = SimpleNamespace(notify=self._notify)

    def _notify(self, method: str, params: object) -> None:
        self.notifications.append((method, params))

    def feature(self, name: str):
        def register(handler: object) -> object:
            self.handlers[name] = handler
            return handler

        return register

    def text_document_publish_diagnostics(self, params) -> None:
        self.published.append(params.uri)


def test_saving_reloads_the_graph_and_reports_its_state(tmp_path: Path) -> None:
    resolver = _Resolver()
    workspace = WorkspaceState(
        tmp_path, ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=resolver)
    )
    server = _Server()
    register_diagnostic_handlers(server, workspace)
    first = (tmp_path / "a.py").as_uri()
    second = (tmp_path / "b.py").as_uri()
    for uri in (first, second):
        server.handlers["textDocument/didOpen"](
            SimpleNamespace(text_document=SimpleNamespace(uri=uri, text="x = 1\n", version=1))
        )
    server.published.clear()
    calls_before = resolver.calls

    server.handlers["textDocument/didSave"](
        SimpleNamespace(text_document=SimpleNamespace(uri=first))
    )

    assert resolver.calls == calls_before + 1
    assert sorted(server.published) == sorted([first, second])
    method, params = server.notifications[-1]
    assert method == "stackemic/graphStatus"
    assert params["state"] == "not_loaded"
    assert "ModuleNotFoundError" in params["message"]
