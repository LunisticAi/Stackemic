from __future__ import annotations

from .metadata_types import MetadataModel
from .reconciled_types import ProjectAnalysis, ReconciledDocument, ReconciledModel
from .source_types import SourceIndex, SourceModel, SourceRange
from .types import StackemicDiagnostic

# Class-level settings that Stackemic reads from a model.
MODEL_SETTINGS = (
    "__tablename__",
    "__route__",
    "__enums__",
    "__constraints__",
    "__indexes__",
    "__rate_limit__",
    "__auth__",
    "__policies__",
    "__validation__",
    "__resilience__",
    "__events__",
    "__audit__",
    "__network__",
    "__namespace__",
    "__tenant_key__",
    "__embedded__",
)


def check_model_metadata(
    context: ReconciledDocument | ProjectAnalysis,
    *,
    metadata_trusted: bool = True,
) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    source = _source_index(context)
    document = _document(context)
    served_stacks = (
        {stack.name for stack in context.metadata.stacks.values()}
        if context.metadata is not None
        else set()
    )

    for model in source.models:
        reconciled = _find_reconciled_model(document, model)

        magic = {entry.name: entry for entry in model.magic}
        field_names = {field.name for field in model.fields}

        for magic_name, magic_value in magic.items():
            allowed_magic = {*MODEL_SETTINGS, "__model_plugins__"}
            if model.is_factory_template:
                allowed_magic.add("__name__")
            if (
                magic_name.startswith("__")
                and magic_name.endswith("__")
                and magic_name not in allowed_magic
            ):
                diagnostics.append(
                    StackemicDiagnostic(
                        code="STACKEMIC_MAGIC_UNKNOWN",
                        message=(
                            f"Class-level metadata '{magic_name}' is not recognized on model '{model.name}'"
                        ),
                        severity="error",
                        range=magic_value.range,
                        quick_fix="remove_unknown_magic",
                    )
                )

        enums_value = magic.get("__enums__")
        if enums_value is not None and isinstance(enums_value.value, dict):
            for key in enums_value.value.keys():
                if key not in field_names:
                    diagnostics.append(
                        StackemicDiagnostic(
                            code="STACKEMIC_ENUM_FIELD_UNKNOWN",
                            message=f"__enums__ key '{key}' not declared on model",
                            severity="error",
                            range=enums_value.range,
                            quick_fix=None,
                        )
                    )
        elif enums_value is not None and isinstance(enums_value.value, list):
            pass

        if "__model_plugins__" in magic:
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED",
                    message="__model_plugins__ is removed; pass plugin instances via Stack composition only",
                    severity="error",
                    range=magic["__model_plugins__"].range,
                    quick_fix="remove_legacy_model_plugins",
                )
            )

        if model.is_factory_template:
            continue

        if not metadata_trusted:
            continue

        if reconciled is None or reconciled.metadata is None:
            if model.is_stack_surface and model.name in served_stacks:
                # The graph lists a Stack without endpoints as a stack only, not as a model.
                continue
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_METADATA_MODEL_MISSING",
                    message=(
                        f"The app does not serve {model.name}: it is not in stacks=[...] "
                        "and no Stack in stacks=[...] uses it."
                    ),
                    severity="warning",
                    range=model_range(model),
                )
            )
        else:
            metadata_model = reconciled.metadata
            metadata_fields = {field.name for field in metadata_model.fields}
            source_fields = {field.name for field in model.fields}
            fields_by_name = {field.name: field for field in model.fields}
            for field_name in sorted(source_fields - metadata_fields):
                diagnostics.append(
                    StackemicDiagnostic(
                        code="STACKEMIC_METADATA_FIELD_MISSING",
                        message=(
                            f"The app has no column {field_name} on {model.name}. "
                            "Save to reload the graph; if it stays, check the field declaration."
                        ),
                        severity="warning",
                        range=fields_by_name[field_name].range,
                    )
                )

            _add_model_route_base_diagnostics(diagnostics, model, metadata_model)
            _add_model_index_diagnostics(diagnostics, model, metadata_model)

    if metadata_trusted and isinstance(document, ReconciledDocument):
        for metadata_model_name in document.unmatched_metadata_models:
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE",
                    message=(
                        f"The app has {metadata_model_name.rpartition(':')[2]} in this module, "
                        "but this file does not define it. Save to reload the graph."
                    ),
                    severity="warning",
                    range=SourceRange(
                        path=document.source.path,
                        start_line=1,
                        start_col=0,
                        end_line=1,
                        end_col=1,
                    ),
                )
            )

    return diagnostics


def _document(context: ReconciledDocument | ProjectAnalysis) -> ReconciledDocument:
    if isinstance(context, ReconciledDocument):
        return context
    return context.document


def _source_index(context: ReconciledDocument | ProjectAnalysis) -> SourceIndex:
    return context.source


def _find_reconciled_model(
    document: ReconciledDocument, model: SourceModel
) -> ReconciledModel | None:
    if not isinstance(document, ReconciledDocument):
        return None
    for candidate in document.models:
        if candidate.source is not None and candidate.source.name == model.name:
            return candidate
    return None


def _add_model_route_base_diagnostics(
    diagnostics: list[StackemicDiagnostic],
    model: SourceModel,
    metadata_model: MetadataModel,
) -> None:
    # Placeholder hook for route-base checks (kept explicit for future extension)
    del diagnostics, model, metadata_model


def _add_model_index_diagnostics(
    diagnostics: list[StackemicDiagnostic],
    model: SourceModel,
    metadata_model: MetadataModel,
) -> None:
    # Placeholder hook for index-related checks (kept explicit for future extension)
    del diagnostics, model, metadata_model


def model_range(model: SourceModel) -> SourceRange:
    """The class name: the smallest range that names the model."""
    if model.name_range is not None:
        return model.name_range
    if model.range is None:
        return SourceRange(path=model.path, start_line=1, start_col=0, end_line=1, end_col=1)
    return SourceRange(
        path=model.range.path,
        start_line=model.range.start_line,
        start_col=model.range.start_col,
        end_line=model.range.end_line,
        end_col=model.range.end_col,
    )
