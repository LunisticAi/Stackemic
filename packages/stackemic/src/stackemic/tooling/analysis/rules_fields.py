from __future__ import annotations

from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .source_types import SourceField, SourceIndex, SourceModel
from .types import StackemicDiagnostic


def check_field_declarations(
    context: ReconciledDocument | ProjectAnalysis,
) -> list[StackemicDiagnostic]:
    source = _source_index(context)
    diagnostics: list[StackemicDiagnostic] = []
    for model in source.models:
        for field in model.fields:
            diagnostics.extend(_field_diagnostics(model, field))
    return diagnostics


def _source_index(context: ReconciledDocument | ProjectAnalysis) -> SourceIndex:
    return context.source


def _field_diagnostics(model: SourceModel, field: SourceField) -> list[StackemicDiagnostic]:
    if field.annotation is None:
        return [
            StackemicDiagnostic(
                code="STACKEMIC_FIELD_TYPE_REQUIRED",
                message=(
                    f"Model field '{field.name}' on '{model.name}' requires an annotation for static typing"
                ),
                severity="error",
                range=field.range,
                quick_fix="add_field_annotation",
            )
        ]
    if field.name == "id" and field.annotation == "str" and not field.has_value:
        return [
            StackemicDiagnostic(
                code="STACKEMIC_ID_DEFAULT_RECOMMENDED",
                message=(
                    f"'{model.name}.id' has no default, so each new row must set it. "
                    "Declare mapped_column(String(36), primary_key=True, default=...) to generate it"
                ),
                severity="info",
                range=field.range,
            )
        ]
    return []
