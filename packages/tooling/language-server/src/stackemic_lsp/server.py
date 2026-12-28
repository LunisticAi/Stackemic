from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from stackemic.tooling.analysis import AnalyzerConfig, RepositoryAnalyzer
from stackemic.tooling.analysis.config import DEFAULT_METADATA_TIMEOUT_MS
from stackemic.version import __version__

from .features import (
    register_command_handlers,
    register_completion_handlers,
    register_diagnostic_handlers,
    register_hover_handlers,
    register_inlay_hint_handlers,
    register_semantic_tokens_handlers,
    register_symbol_handlers,
)
from .features.code_actions import register_code_action_handlers
from .workspace import WorkspaceState


def _project_root_from_arg(value: str | None) -> Path:
    return Path(value).resolve() if value else Path.cwd().resolve()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="stackemic-lsp",
        description="Stackemic language server. An editor starts it and talks to it on stdio.",
    )
    parser.add_argument("--version", action="store_true", help="Print the version and exit")
    parser.add_argument("--stdio", action="store_true", help="Use stdio, the only transport")
    parser.add_argument("--metadata.module", default=None, dest="metadata_module")
    parser.add_argument("--metadata.symbol", default="app", dest="metadata_symbol")
    parser.add_argument(
        "--metadata.importPath",
        action="append",
        default=[],
        dest="metadata_import_paths",
    )
    parser.add_argument(
        "--metadata.timeoutMs",
        type=int,
        default=DEFAULT_METADATA_TIMEOUT_MS,
        dest="metadata_timeout_ms",
    )
    parser.add_argument("--metadata.artifactsPath", default=None, dest="metadata_artifacts_path")
    parser.add_argument("--metadata.python", default=None, dest="metadata_python")
    parser.add_argument("--project-root", default=None, dest="project_root")
    parser.add_argument(
        "--workspace-trusted",
        action="store_true",
        dest="workspace_trusted",
        help="The client has granted Workspace Trust; the project code may be imported.",
    )
    args, _ = parser.parse_known_args(argv)

    if args.version:
        print(f"stackemic-lsp {__version__}")
        return 0

    from pygls.lsp.server import LanguageServer

    project_root = _project_root_from_arg(args.project_root)
    config = AnalyzerConfig(
        project_root=project_root,
        metadata_module=args.metadata_module or None,
        metadata_symbol=args.metadata_symbol,
        metadata_import_paths=tuple(args.metadata_import_paths),
        metadata_timeout_ms=args.metadata_timeout_ms,
        metadata_artifacts_path=Path(args.metadata_artifacts_path).resolve()
        if args.metadata_artifacts_path
        else None,
        metadata_python=args.metadata_python or None,
        trusted=args.workspace_trusted,
    )
    analyzer = RepositoryAnalyzer(config)
    workspace = WorkspaceState(project_root=project_root, analyzer=analyzer)

    from lsprotocol.types import TextDocumentSyncKind

    ls = LanguageServer(
        name="stackemic-lsp",
        version=__version__,
        text_document_sync_kind=TextDocumentSyncKind.Full,
    )

    register_diagnostic_handlers(ls, workspace)
    register_completion_handlers(ls, workspace)
    register_hover_handlers(ls, workspace)
    register_semantic_tokens_handlers(ls, workspace)
    register_code_action_handlers(ls, workspace)
    register_command_handlers(ls, workspace)
    register_symbol_handlers(ls, workspace)
    register_inlay_hint_handlers(ls, workspace)

    ls.start_io()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
