from __future__ import annotations

from typing import TYPE_CHECKING

from stackemic.tooling.analysis.reconciled_types import ReconciledEndpoint
from stackemic.tooling.analysis.source_types import SourceRange

from ..protocol import _text_document, source_range_to_lsp
from ..workspace import WorkspaceState

if TYPE_CHECKING:
    from lsprotocol.types import DocumentSymbolParams, WorkspaceSymbolParams
    from pygls.lsp.server import LanguageServer


def _location(range_: SourceRange, source: str = "") -> dict[str, object]:
    return {"uri": "", "range": source_range_to_lsp(range_, source)}


def _contains(query: str, value: str) -> bool:
    if not query:
        return True
    return query in value.lower()


def _endpoint_display_name(endpoint: ReconciledEndpoint) -> str:
    if endpoint.metadata is not None:
        return f"{endpoint.metadata.http_method} {endpoint.metadata.path}"
    return f"{endpoint.model_name}.{endpoint.method_name}"


def register_symbol_handlers(ls: LanguageServer, workspace: WorkspaceState) -> None:
    @ls.feature("textDocument/documentSymbol")
    def document_symbol(params: DocumentSymbolParams) -> list[dict[str, object]]:
        uri = _text_document(params).uri
        result = workspace.analyses.get(uri)
        if not result:
            return []

        document = result.document
        source = workspace.documents.get(uri, "")
        symbols: list[dict[str, object]] = []

        for model in document.models:
            if model.source is None or model.source.range is None:
                continue

            symbols.append(
                {
                    "name": model.metadata_name,
                    "kind": 5,
                    "selectionRange": _location(model.source.range, source)["range"],
                    "range": _location(model.source.range, source)["range"],
                }
            )

            for field in model.fields:
                if field.source is not None:
                    symbols.append(
                        {
                            "name": field.source.name,
                            "kind": 8,
                            "selectionRange": _location(field.source.range, source)["range"],
                            "range": _location(field.source.range, source)["range"],
                        }
                    )

            if model.source is not None:
                for method in model.source.methods:
                    symbols.append(
                        {
                            "name": method.name,
                            "kind": 6,
                            "selectionRange": _location(method.range, source)["range"],
                            "range": _location(method.range, source)["range"],
                        }
                    )

                    endpoint = next(
                        (item for item in document.endpoints if item.source is method), None
                    )
                    if endpoint is not None:
                        symbols.append(
                            {
                                "name": _endpoint_display_name(endpoint),
                                "kind": 6,
                                "selectionRange": _location(method.range, source)["range"],
                                "range": _location(method.range, source)["range"],
                            }
                        )

                    for decorator in method.decorators:
                        if decorator.range is not None:
                            symbols.append(
                                {
                                    "name": decorator.name,
                                    "kind": 11,
                                    "selectionRange": _location(decorator.range, source)["range"],
                                    "range": _location(decorator.range, source)["range"],
                                }
                            )

                        for option in decorator.option_ranges:
                            symbols.append(
                                {
                                    "name": option.name,
                                    "kind": 14,
                                    "selectionRange": _location(option.range, source)["range"],
                                    "range": _location(option.range, source)["range"],
                                }
                            )

        for stack_call in document.source.stack_calls:
            symbols.append(
                {
                    "name": stack_call.name,
                    "kind": 18,
                    "selectionRange": _location(stack_call.range, source)["range"],
                    "range": _location(stack_call.range, source)["range"],
                }
            )

        for plugin_name, _, plugin_range in document.source.plugin_calls:
            symbols.append(
                {
                    "name": plugin_name,
                    "kind": 6,
                    "selectionRange": _location(plugin_range, source)["range"],
                    "range": _location(plugin_range, source)["range"],
                }
            )

        return symbols

    @ls.feature("workspace/symbol")
    def workspace_symbol(params: WorkspaceSymbolParams) -> list[dict[str, object]]:
        query = getattr(params, "query", "")
        if not isinstance(query, str):
            return []

        query_lower = query.lower()
        symbols: list[dict[str, object]] = []

        for uri, analysis in workspace.analyses.items():
            document = analysis.document
            source = workspace.documents.get(uri, "")

            for model in document.models:
                if model.source is None or model.source.range is None:
                    continue
                if _contains(query_lower, model.metadata_name):
                    symbols.append(
                        {
                            "name": model.metadata_name,
                            "kind": 5,
                            "location": {
                                "uri": uri,
                                "range": _location(model.source.range, source)["range"],
                            },
                        }
                    )

                for field in model.fields:
                    if field.source is not None and _contains(query_lower, field.source.name):
                        symbols.append(
                            {
                                "name": f"{model.metadata_name}.{field.source.name}",
                                "kind": 8,
                                "location": {
                                    "uri": uri,
                                    "range": _location(field.source.range, source)["range"],
                                },
                            }
                        )

                if model.source is not None:
                    for method in model.source.methods:
                        endpoint = next(
                            (item for item in document.endpoints if item.source is method), None
                        )
                        for endpoint_name in (
                            method.name,
                            _endpoint_display_name(endpoint)
                            if endpoint
                            else f"{model.metadata_name}.{method.name}",
                        ):
                            if _contains(query_lower, endpoint_name):
                                symbols.append(
                                    {
                                        "name": endpoint_name,
                                        "kind": 6,
                                        "location": {
                                            "uri": uri,
                                            "range": _location(method.range, source)["range"],
                                        },
                                    }
                                )

            for stack_call in document.source.stack_calls:
                if _contains(query_lower, stack_call.name):
                    symbols.append(
                        {
                            "name": stack_call.name,
                            "kind": 18,
                            "location": {
                                "uri": uri,
                                "range": _location(stack_call.range, source)["range"],
                            },
                        }
                    )

            for plugin_name, _, plugin_range in document.source.plugin_calls:
                if _contains(query_lower, plugin_name):
                    symbols.append(
                        {
                            "name": plugin_name,
                            "kind": 6,
                            "location": {
                                "uri": uri,
                                "range": _location(plugin_range, source)["range"],
                            },
                        }
                    )

        return symbols
