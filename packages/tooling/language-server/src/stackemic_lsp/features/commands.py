from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from stackemic.tooling.analysis.reconciled_types import (
    ProjectAnalysis,
    ReconciledModel,
)
from stackemic.tooling.analysis.source_types import SourceMethod

from stackemic_lsp.protocol import (
    CommandRequest,
    endpoint_hover_result,
    jsonable_metadata,
    parse_command_request,
)
from stackemic_lsp.workspace import WorkspaceState

if TYPE_CHECKING:
    from pygls.lsp.server import LanguageServer


COMMANDS = (
    "stackemic.showRoutes",
    "stackemic.showStackemicConfig",
    "stackemic.explainEndpoint",
    "stackemic.showMetadataSnapshot",
    "stackemic.refreshMetadata",
)


def _analysis_for_command(
    workspace: WorkspaceState, request: CommandRequest
) -> ProjectAnalysis | None:
    result = workspace.analyses.get(request.uri)
    if result:
        return result
    if request.text:
        result = workspace.analyzer.analyze_source(request.path, request.text)
        workspace.documents[request.uri] = request.text
        workspace.analyses[request.uri] = result
        return result
    return None


def _command_error(code: str, message: str) -> dict[str, object]:
    return {"kind": "error", "code": code, "message": message}


def _find_method_at_position(
    result: ProjectAnalysis, line: int | None, character: int | None
) -> tuple[ReconciledModel, SourceMethod] | None:
    if line is None or character is None:
        return None
    for model in result.document.models:
        if model.source is None:
            continue
        for method in model.source.methods:
            start_line = method.range.start_line - 1
            end_line = method.range.end_line - 1
            if line < start_line or line > end_line:
                continue
            if line == start_line and character < method.range.start_col:
                continue
            if line == end_line and character > method.range.end_col:
                continue
            return model, method
    return None


def _show_routes_from_analysis(
    result: ProjectAnalysis, request: CommandRequest
) -> dict[str, object]:
    routes: list[dict[str, object]] = []
    for model in result.document.models:
        if model.source is None:
            continue
        for method in model.source.methods:
            endpoint = next(
                (
                    e
                    for e in result.document.endpoints
                    if e.method_name == method.name
                    and e.model_name == model.metadata_name
                    and e.metadata is not None
                ),
                None,
            )
            if endpoint is None or endpoint.metadata is None:
                continue
            metadata = endpoint.metadata
            routes.append(
                {
                    "id": metadata.id,
                    "owner": metadata.owner,
                    "methodName": method.name,
                    "path": metadata.path,
                    "httpMethod": metadata.http_method,
                    "policies": list(metadata.options.get("policies", ())),
                    "health": metadata.options.get("health", "active"),
                    "source": {
                        "uri": request.uri,
                        "line": method.range.start_line - 1,
                        "character": method.range.start_col,
                    },
                }
            )
    return {"kind": "routes", "title": "Stackemic routes", "routes": routes}


def register_command_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    def execute_command(command: str, arguments: list[object]) -> object | None:
        try:
            request = parse_command_request(command, arguments)
        except ValueError as exc:
            return _command_error("STACKEMIC_COMMAND_INVALID", str(exc))

        result = _analysis_for_command(workspace, request)
        if not result:
            return _command_error(
                "STACKEMIC_DOCUMENT_NOT_ANALYZED",
                "Open a Python file in this workspace first.",
            )

        if command == "stackemic.showRoutes":
            if result.metadata is None:
                return _command_error(
                    "STACKEMIC_METADATA_SOURCE_MISSING", "metadata snapshot is unavailable"
                )
            return _show_routes_from_analysis(result, request)

        if command == "stackemic.showMetadataSnapshot":
            if result.metadata is None:
                return _command_error(
                    "STACKEMIC_METADATA_SOURCE_MISSING", "metadata snapshot is unavailable"
                )
            return {
                "kind": "json",
                "title": "Stackemic metadata snapshot",
                "value": jsonable_metadata(result.metadata),
            }

        if command == "stackemic.showStackemicConfig":
            if result.metadata is None:
                return _command_error(
                    "STACKEMIC_METADATA_SOURCE_MISSING", "metadata snapshot is unavailable"
                )
            return {
                "kind": "json",
                "title": "Stackemic configuration",
                "value": jsonable_metadata(result.metadata.config),
            }

        if command == "stackemic.explainEndpoint":
            if request.line is None or request.character is None:
                return _command_error(
                    "STACKEMIC_ENDPOINT_NOT_SELECTED",
                    "Place the cursor inside an endpoint method.",
                )
            line, character = workspace.source_position(
                request.uri, request.line, request.character
            )
            match = _find_method_at_position(result, line, character)
            if not match:
                return _command_error(
                    "STACKEMIC_ENDPOINT_NOT_SELECTED",
                    "Place the cursor inside an endpoint method.",
                )
            if result.metadata is None:
                return _command_error(
                    "STACKEMIC_METADATA_SOURCE_MISSING", "metadata snapshot is unavailable"
                )
            model, method = match
            hover = endpoint_hover_result(
                model_name=model.metadata_name if hasattr(model, "metadata_name") else "",
                method_name=method.name,
                analysis=result.document,
            )
            contents = hover.get("contents", {})
            markdown = contents.get("value", "") if isinstance(contents, dict) else ""
            return {
                "kind": "markdown",
                "title": f"{model.metadata_name}.{method.name}",
                "markdown": markdown,
            }

        if command == "stackemic.refreshMetadata":
            from stackemic_lsp.features.diagnostics import _publish_diagnostics

            refreshed = workspace.refresh_metadata()
            for uri, analysis in refreshed.items():
                _publish_diagnostics(ls, uri, analysis, workspace.documents.get(uri, ""))
            semantic_refresh = getattr(ls, "workspace_semantic_tokens_refresh", None)
            if callable(semantic_refresh):
                semantic_refresh(None)
            inlay_refresh = getattr(ls, "workspace_inlay_hint_refresh", None)
            if callable(inlay_refresh):
                inlay_refresh(None)
            return {
                "kind": "refresh",
                "message": "Metadata refreshed.",
                "documentCount": len(refreshed),
            }

        return _command_error("STACKEMIC_COMMAND_UNKNOWN", f"Unsupported command: {command}")

    def command_handler(command: str) -> Callable[..., object | None]:
        # ``Any``, not ``object``: pygls passes its server first to a handler whose first
        # parameter accepts one.
        def handler(*arguments: Any) -> object | None:
            return execute_command(command, list(arguments))

        return handler

    for command_name in COMMANDS:
        ls.command(command_name)(command_handler(command_name))
