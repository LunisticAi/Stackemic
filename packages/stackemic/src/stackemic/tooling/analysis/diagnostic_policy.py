"""The single table of editor diagnostic codes: severity, category, and documentation.

Categories:

- `source`: the code is wrong on its own; the app fails at import, startup, or request
  time (`error`), or probably does not behave as written (`warning`).
- `advice`: a recommendation (`info`).
- `drift`: the source and the loaded app disagree. Drift is a `warning`, and it is
  shown only for saved files, because the graph reloads when a file is saved.
- `graph`: the app graph could not load. The resolver sets the severity: `error` for
  a configured application, `warning` for a discovered one.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Literal

from .types import StackemicDiagnostic

DOCS_PAGE = (
    "https://github.com/LunisticAi/Stackemic/blob/main/docs/user/06-capabilities/"
    "14-editor-diagnostics.md"
)

Category = Literal["source", "advice", "drift", "graph"]
Severity = Literal["error", "warning", "info"]


@dataclass(frozen=True)
class DiagnosticPolicy:
    category: Category
    severity: Severity | None
    deprecated: bool = False


def _source(severity: Severity = "error", *, deprecated: bool = False) -> DiagnosticPolicy:
    return DiagnosticPolicy("source", severity, deprecated)


_DRIFT = DiagnosticPolicy("drift", "warning")
_GRAPH = DiagnosticPolicy("graph", None)

POLICY: dict[str, DiagnosticPolicy] = {
    # Source errors: the app fails at import, startup, or request time.
    "STACKEMIC_PARSE_ERROR": _source(),
    "STACKEMIC_APPLICATION_MANIFEST_INVALID": _source(),
    "STACKEMIC_CONSTELLATION_TEMPLATE_UNKNOWN": _source(),
    "STACKEMIC_DECORATOR_OPTION_UNKNOWN": _source(),
    "STACKEMIC_ENDPOINT_CLS_FORBIDDEN": _source(),
    "STACKEMIC_ENDPOINT_DICT_NATIVE_IN_COMMON": _source(),
    "STACKEMIC_ENDPOINT_DICT_UNKNOWN_KEY": _source(),
    "STACKEMIC_ENDPOINT_MANUAL_SESSION_FORBIDDEN": _source(),
    "STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN": _source(),
    "STACKEMIC_ENDPOINT_SELF_REQUIRED": _source(),
    "STACKEMIC_ENUM_FIELD_UNKNOWN": _source(),
    "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED": _source(),
    "STACKEMIC_FIELD_TYPE_REQUIRED": _source(),
    "STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED": _source(deprecated=True),
    "STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN": _source(),
    "STACKEMIC_METHOD_KIND_CONFLICT": _source(),
    "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED": _source(),
    "STACKEMIC_PLUGIN_OPTION_REQUIRED": _source(),
    "STACKEMIC_PLUGIN_OPTION_UNKNOWN": _source(),
    "STACKEMIC_RESERVED_ROUTE_NAME": _source(),
    "STACKEMIC_ROUTE_PARAM_MISSING": _source(),
    "STACKEMIC_STACK_PLUGIN_INVALID": _source(),
    "STACKEMIC_STACK_PRIMARY_INVALID": _source(),
    "STACKEMIC_STREAM_CONTEXT_REQUIRED": _source(),
    "STACKEMIC_STREAM_HTTP_METHOD_INVALID": _source(),
    "STACKEMIC_WATCH_FOLDER_GLOB": _source(),
    "STACKEMIC_WATCH_FOLDER_PATH": _source(),
    "STACKEMIC_WATCH_PARAMETERS": _source(),
    "STACKEMIC_WATCH_PATH_REQUIRED": _source(),
    # Source warnings: the app runs, but probably not as written.
    "STACKEMIC_FIELD_PARAM_TYPE_MISMATCH": _source("warning"),
    "STACKEMIC_MAGIC_UNKNOWN": _source("warning"),
    "STACKEMIC_MCP_NAME_NOT_PORTABLE": _source("warning"),
    "STACKEMIC_NESTED_STACK_DISCOURAGED": _source("warning"),
    "STACKEMIC_PLUGIN_INACTIVE": _source("warning"),
    "STACKEMIC_WATCH_FOLDER_OVERLAP": _source("warning"),
    # Advice.
    "STACKEMIC_ENDPOINT_RETURN_TYPE_RECOMMENDED": DiagnosticPolicy("advice", "info"),
    "STACKEMIC_ID_DEFAULT_RECOMMENDED": DiagnosticPolicy("advice", "info"),
    # Drift between the saved source and the loaded app.
    "STACKEMIC_METADATA_FIELD_MISSING": _DRIFT,
    "STACKEMIC_METADATA_MODEL_MISSING": _DRIFT,
    "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE": _DRIFT,
    "STACKEMIC_METADATA_RECONCILE_MISS": _DRIFT,
    "STACKEMIC_ROUTE_CLIENT_OPERATION_MISSING": _DRIFT,
    "STACKEMIC_ROUTE_HEALTH_MISMATCH": _DRIFT,
    "STACKEMIC_ROUTE_METHOD_MISMATCH": _DRIFT,
    "STACKEMIC_ROUTE_MISSING_IN_METADATA": _DRIFT,
    "STACKEMIC_ROUTE_MISSING_IN_SOURCE": _DRIFT,
    "STACKEMIC_ROUTE_OPTION_MISMATCH": _DRIFT,
    "STACKEMIC_ROUTE_PATH_MISMATCH": _DRIFT,
    "STACKEMIC_ROUTE_POLICY_MISMATCH": _DRIFT,
    # The app graph did not load.
    "STACKEMIC_METADATA_APPLICATION_IDENTITY_INVALID": _GRAPH,
    "STACKEMIC_METADATA_APPLICATION_MISMATCH": _GRAPH,
    "STACKEMIC_METADATA_ARTIFACT_INVALID": _GRAPH,
    "STACKEMIC_METADATA_CONFIG_INVALID": _GRAPH,
    "STACKEMIC_METADATA_IMPORT_FAILED": _GRAPH,
    "STACKEMIC_METADATA_SOURCE_MISSING": _GRAPH,
    "STACKEMIC_METADATA_SYMBOL_MISSING": _GRAPH,
    "STACKEMIC_METADATA_TIMEOUT": _GRAPH,
    "STACKEMIC_METADATA_WORKER_UNAVAILABLE": _GRAPH,
    "STACKEMIC_METADATA_WORKSPACE_UNTRUSTED": _GRAPH,
}


def docs_url(code: str) -> str:
    """The documentation of one code: a heading of the editor diagnostics page."""
    return f"{DOCS_PAGE}#{code.lower()}"


def apply_policy(
    diagnostics: Iterable[StackemicDiagnostic], *, unsaved: bool
) -> list[StackemicDiagnostic]:
    """Set each severity from the table, and hide drift for a file with unsaved changes."""
    result = []
    for diagnostic in diagnostics:
        policy = POLICY[diagnostic.code]
        if unsaved and policy.category == "drift":
            continue
        if policy.severity is not None and policy.severity != diagnostic.severity:
            diagnostic = replace(diagnostic, severity=policy.severity)
        result.append(diagnostic)
    return result


__all__ = ["DOCS_PAGE", "POLICY", "DiagnosticPolicy", "apply_policy", "docs_url"]
