"""Rules for runtime diagnostics projected through canonical metadata."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from .reconciled_types import ReconciledDocument
from .source_types import SourceRange
from .types import StackemicDiagnostic


def check_runtime_plugin_diagnostics(
    document: ReconciledDocument,
) -> list[StackemicDiagnostic]:
    metadata = document.metadata
    if metadata is None:
        return []
    topology = metadata.artifacts.runtime_topology
    if not isinstance(topology, Mapping):
        return []
    raw_diagnostics = topology.get("plugin_diagnostics")
    if not isinstance(raw_diagnostics, Sequence) or isinstance(
        raw_diagnostics, (str, bytes, bytearray)
    ):
        return []

    source_locations = _source_locations(document)
    diagnostics: list[StackemicDiagnostic] = []
    seen: set[tuple[str, str, str, str]] = set()
    for raw in raw_diagnostics:
        if not isinstance(raw, Mapping):
            continue
        code = str(raw.get("code") or "").strip()
        plugin = str(raw.get("plugin") or "").strip()
        if (
            code
            not in {
                "STACKEMIC_PLUGIN_INACTIVE",
                "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED",
            }
            or not plugin
        ):
            continue
        raw_locations = raw.get("locations")
        if not isinstance(raw_locations, Sequence) or isinstance(
            raw_locations, (str, bytes, bytearray)
        ):
            continue
        reason = str(raw.get("reason") or "provider state is unavailable").strip()
        behavior = str(raw.get("behavior") or "").strip()
        remedy = str(raw.get("remedy") or "").strip()
        scope = str(raw.get("scope") or "app").strip()
        for raw_location in raw_locations:
            location = str(raw_location or "").strip()
            source_range = source_locations.get(location) or _plugin_range(
                document, location, scope=scope
            )
            if source_range is None:
                continue
            key = (code, plugin, scope, location)
            if key in seen:
                continue
            seen.add(key)
            message = f"Plugin '{plugin}' is {raw.get('status', 'inactive')} in scope '{scope}': {reason}."
            if behavior:
                message += f" Behavior: {behavior.rstrip('.')}."
            if remedy:
                message += f" Remedy: {remedy}"
            diagnostics.append(
                StackemicDiagnostic(
                    code=code,
                    message=message,
                    severity="warning",
                    range=source_range,
                    source="stackemic-runtime",
                )
            )
    return diagnostics


def _plugin_range(document: ReconciledDocument, location: str, *, scope: str) -> SourceRange | None:
    """The call that passes the plugin, for a location that names the class of the plugin.

    The class can be in another file or package, so its name alone finds the call. Two calls
    of the same class do not tell which one the runtime reports, so they give no place.
    """
    plugin_class = location.rpartition(":")[2]
    if scope == "app":
        calls = [entry for app_call in document.source.app_calls for entry in app_call.plugins]
    else:
        calls = [(name, call_range) for name, _, call_range in document.source.plugin_calls]
        calls.extend(document.source.plugin_classes)
    ranges = [call_range for name, call_range in calls if name == plugin_class]
    return ranges[0] if len(ranges) == 1 else None


def _source_locations(document: ReconciledDocument) -> dict[str, SourceRange]:
    locations: dict[str, SourceRange] = {}
    for model in document.models:
        source_model = model.source
        if source_model is None:
            continue
        module = str(model.module or "").strip()
        if not module:
            continue
        if source_model.range is not None:
            locations[f"{module}:{source_model.name}"] = source_model.range
        for method in source_model.methods:
            locations[f"{module}:{source_model.name}.{method.name}"] = method.range
    return locations


__all__ = ["check_runtime_plugin_diagnostics"]
