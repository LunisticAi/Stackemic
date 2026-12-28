from __future__ import annotations

from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .source_types import SourceIndex
from .types import StackemicDiagnostic


def check_plugin_calls(context: ReconciledDocument | ProjectAnalysis) -> list[StackemicDiagnostic]:
    source = _source_index(context)
    diagnostics: list[StackemicDiagnostic] = []

    plugin_defs = {plugin.name: plugin for plugin in source.plugins}
    classes = [(name, (), rng) for name, rng in source.plugin_classes]
    for plugin_name, call_kwargs, rng in (*source.plugin_calls, *classes):
        plugin = plugin_defs.get(plugin_name)
        if plugin is None:
            continue

        declared = (
            set(plugin.required_options)
            | set(plugin.default_options)
            | set(plugin.optional_options)
        )
        provided = set(call_kwargs)
        unknown = sorted(provided - declared)
        option_ranges = {
            option.option_name: option.range
            for option in source.plugin_options
            if option.call_range == rng
        }
        for key in unknown:
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_PLUGIN_OPTION_UNKNOWN",
                    message=f"Unknown option '{key}' for plugin '{plugin_name}'",
                    severity="error",
                    range=option_ranges.get(key, rng),
                )
            )
        for required in plugin.required_options:
            if required not in provided:
                diagnostics.append(
                    StackemicDiagnostic(
                        code="STACKEMIC_PLUGIN_OPTION_REQUIRED",
                        message=f"Required option '{required}' missing on plugin '{plugin_name}'",
                        severity="error",
                        range=rng,
                    )
                )
    return diagnostics


def _source_index(context: ReconciledDocument | SourceIndex | ProjectAnalysis) -> SourceIndex:
    return context.source if isinstance(context, (ReconciledDocument, ProjectAnalysis)) else context
