from __future__ import annotations

from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .source_types import SourceIndex
from .types import StackemicDiagnostic


def check_stack_calls(
    context: ReconciledDocument | ProjectAnalysis,
    *,
    metadata_trusted: bool = True,
) -> list[StackemicDiagnostic]:
    source = _source_index(context)
    diagnostics: list[StackemicDiagnostic] = []
    constellation_names = {m.name for m in source.models if m.is_constellation}
    stack_surface_names = {m.name for m in source.models if m.is_stack_surface}
    metadata_primary_names = (
        {name.rsplit(":", 1)[-1] for name in context.metadata.models}
        | {model.name for model in context.metadata.models.values()}
        if context.metadata is not None
        else set()
    )
    imported_primary_names = {
        import_.local_name for import_ in source.imports if import_.name in metadata_primary_names
    }
    imported_names = {import_.local_name for import_ in source.imports}
    valid_primary_names = (
        {m.name for m in source.models}
        | metadata_primary_names
        | imported_primary_names
        | {"BaseModel", "Model", "StackemicModel"}
    )

    for call in source.stack_calls:
        if not call.raw_arguments:
            continue

        primary = call.raw_arguments[0]
        if primary.kind == "name" and primary.text in constellation_names:
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_STACK_PRIMARY_INVALID",
                    message="Stack primary cannot be a Constellation",
                    severity="error",
                    range=primary.range,
                )
            )
        elif primary.kind == "string":
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_STACK_PRIMARY_INVALID",
                    message="Invalid Stack primary argument",
                    severity="error",
                    range=primary.range,
                )
            )
        elif (
            primary.kind == "name"
            and primary.text not in valid_primary_names
            and (metadata_trusted or primary.text not in imported_names)
        ):
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_STACK_PRIMARY_INVALID",
                    message="Invalid Stack primary argument",
                    severity="error",
                    range=primary.range,
                )
            )

        for arg in call.raw_arguments:
            if arg.kind != "name" or arg.text not in stack_surface_names:
                continue
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_NESTED_STACK_DISCOURAGED",
                    message=(
                        f"Stack argument '{arg.text}' is already an authored Stack class. "
                        "Register it directly or compose raw BaseModel classes instead."
                    ),
                    severity="warning",
                    range=arg.range,
                )
            )

        if call.has_model_plugins:
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED",
                    message="Stack(model_plugins=...) is removed",
                    severity="error",
                    range=call.model_plugins_range or call.range,
                )
            )

        for arg in call.plugin_arguments:
            if arg.kind in {"string", "number", "dict", "list", "tuple", "set"}:
                diagnostics.append(
                    StackemicDiagnostic(
                        code="STACKEMIC_STACK_PLUGIN_INVALID",
                        message="A plugins entry must be a plugin or its class",
                        severity="error",
                        range=arg.range,
                    )
                )

    return diagnostics


def _source_index(context: ReconciledDocument | ProjectAnalysis) -> SourceIndex:
    return context.source
