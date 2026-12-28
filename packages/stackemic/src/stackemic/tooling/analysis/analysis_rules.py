from __future__ import annotations

from pathlib import Path

from .metadata_types import MetadataDiagnostic
from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .rules_body import check_endpoint_body_references
from .rules_constellation import check_constellation_templates
from .rules_endpoint import check_endpoint_signatures
from .rules_endpoint_dictionary import check_endpoint_dictionaries
from .rules_fields import check_field_declarations
from .rules_mcp_names import check_mcp_names
from .rules_method_contract import check_method_contracts
from .rules_method_kind import check_method_kinds
from .rules_model import check_model_metadata
from .rules_plugin import check_plugin_calls
from .rules_runtime import check_runtime_plugin_diagnostics
from .rules_stack import check_stack_calls
from .rules_stream import check_stream_contracts
from .source_types import SourceRange
from .types import StackemicDiagnostic


def run_all_rules(
    context: ProjectAnalysis | ReconciledDocument,
    *,
    metadata_trusted: bool = True,
) -> list[StackemicDiagnostic]:
    source = context.source if isinstance(context, ProjectAnalysis) else context.source
    document = context.document if isinstance(context, ProjectAnalysis) else context

    diagnostics: list[StackemicDiagnostic] = []
    diagnostics.extend(check_model_metadata(document, metadata_trusted=metadata_trusted))
    diagnostics.extend(check_field_declarations(document))
    diagnostics.extend(check_stream_contracts(source))
    diagnostics.extend(check_method_kinds(source))
    diagnostics.extend(check_endpoint_body_references(source))
    diagnostics.extend(check_method_contracts(document, metadata_trusted=metadata_trusted))
    if metadata_trusted:
        diagnostics.extend(check_endpoint_signatures(document))
    diagnostics.extend(check_endpoint_dictionaries(document))
    diagnostics.extend(check_mcp_names(document, metadata_trusted=metadata_trusted))
    diagnostics.extend(check_stack_calls(document, metadata_trusted=metadata_trusted))
    diagnostics.extend(check_constellation_templates(source))
    diagnostics.extend(check_plugin_calls(document))
    diagnostics.extend(check_runtime_plugin_diagnostics(document))
    if metadata_trusted:
        diagnostics.extend(_metadata_unmatched_diagnostics(document))

    if metadata_trusted and document.metadata is not None and document.metadata.diagnostics:
        diagnostics.extend(_to_stackemic_diagnostics(document.metadata.diagnostics, source.path))

    return diagnostics


def _metadata_unmatched_diagnostics(document: ReconciledDocument) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    routes = {route.id: route for route in document.metadata.routes} if document.metadata else {}
    for route_id in document.unmatched_metadata_routes:
        route = routes.get(route_id)
        owner = next(
            (
                model
                for model in document.source.models
                if route is not None and model.name == route.owner
            ),
            None,
        )
        served = (
            f"{route.http_method.upper()} {route.path} ({route.owner}.{route.method_name}())"
            if route is not None
            else route_id
        )
        diagnostics.append(
            StackemicDiagnostic(
                code="STACKEMIC_ROUTE_MISSING_IN_SOURCE",
                message=(
                    f"The app serves {served}, but this file has no such endpoint. "
                    "Save to reload the graph."
                ),
                severity="warning",
                range=(owner.name_range if owner is not None and owner.name_range else None)
                or SourceRange(
                    path=document.source.path,
                    start_line=1,
                    start_col=0,
                    end_line=1,
                    end_col=1,
                ),
            )
        )
    return diagnostics


def _to_stackemic_diagnostics(
    diagnostics: tuple[MetadataDiagnostic | object, ...],
    path: Path,
) -> list[StackemicDiagnostic]:
    converted: list[StackemicDiagnostic] = []
    for entry in diagnostics:
        if isinstance(entry, MetadataDiagnostic):
            message = entry.message
            code = entry.code
        else:
            message = str(entry)
            code = "STACKEMIC_METADATA_CONFIG_INVALID"
        converted.append(
            StackemicDiagnostic(
                code=code,
                message=message,
                severity="error",
                range=SourceRange(path=path, start_line=1, start_col=0, end_line=1, end_col=1),
            )
        )
    return converted
