from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from stackemic.tooling.analysis.reconciled_types import ProjectAnalysis

from .protocol import _path_for_uri


class SourceAnalyzer(Protocol):
    def analyze_source(self, path: Path | str, source: str) -> ProjectAnalysis: ...


@dataclass
class WorkspaceState:
    project_root: Path
    analyzer: SourceAnalyzer
    documents: dict[str, str]
    document_versions: dict[str, int]
    analyses: dict[str, ProjectAnalysis]

    def __init__(self, project_root: Path, analyzer: SourceAnalyzer):
        self.project_root = project_root
        self.analyzer = analyzer
        self.documents = {}
        self.document_versions = {}
        self.analyses = {}

    @staticmethod
    def _path_for_uri(uri: str) -> Path:
        return _path_for_uri(uri)

    def open_document(self, uri: str, text: str, *, version: int = 0) -> ProjectAnalysis:
        path = self._path_for_uri(uri)
        self.documents[uri] = text
        self.document_versions[uri] = version
        result = self.analyzer.analyze_source(path, text)
        self.analyses[uri] = result
        return result

    def change_document(
        self, uri: str, text: str, *, version: int | None = None
    ) -> ProjectAnalysis | None:
        current_version = self.document_versions.get(uri)
        if version is not None and current_version is not None and version <= current_version:
            return None
        path = self._path_for_uri(uri)
        self.documents[uri] = text
        if version is not None:
            self.document_versions[uri] = version
        result = self.analyzer.analyze_source(path, text)
        self.analyses[uri] = result
        return result

    def source_position(self, uri: str, line: int, utf16_character: int) -> tuple[int, int]:
        """Convert an LSP UTF-16 position to Python AST UTF-8 byte coordinates."""
        text = self.documents.get(uri, "")
        lines = text.splitlines(keepends=True)
        if line < 0 or line >= len(lines):
            return max(line, 0), 0
        content = lines[line].removesuffix("\n").removesuffix("\r")
        consumed = 0
        codepoint_index = 0
        for value in content:
            width = len(value.encode("utf-16-le")) // 2
            if consumed + width > max(utf16_character, 0):
                break
            consumed += width
            codepoint_index += 1
        return line, len(content[:codepoint_index].encode("utf-8"))

    def close_document(self, uri: str) -> None:
        self.documents.pop(uri, None)
        self.document_versions.pop(uri, None)
        self.analyses.pop(uri, None)

    def ensure_cached(self, uri: str) -> ProjectAnalysis | None:
        if uri not in self.analyses and uri in self.documents:
            path = self._path_for_uri(uri)
            result = self.analyzer.analyze_source(path, self.documents[uri])
            self.analyses[uri] = result
            return result
        return self.analyses.get(uri)

    def refresh_metadata(self) -> dict[str, ProjectAnalysis]:
        """Reload the app graph and analyze every open document again."""
        reload = getattr(self.analyzer, "clear", None) or getattr(
            self.analyzer, "invalidate_metadata", None
        )
        if callable(reload):
            reload()
        for uri, text in list(self.documents.items()):
            path = self._path_for_uri(uri)
            self.analyses[uri] = self.analyzer.analyze_source(path, text)
        return dict(self.analyses)

    def graph_status(self, uri: str) -> dict[str, object]:
        """The app graph state for the document `uri`, for the editor status."""
        graph_state = getattr(self.analyzer, "graph_state", None)
        if not callable(graph_state):
            return {"uri": uri, "state": "none", "message": "", "application": None}
        try:
            state = graph_state(self._path_for_uri(uri))
        except TypeError:
            state = graph_state()
        return {
            "uri": uri,
            "state": state.state,
            "message": state.message,
            "application": state.application,
        }

    def diagnostics_for(self, uri: str) -> ProjectAnalysis | None:
        return self.analyses.get(uri)
