from __future__ import annotations

from stackemic.adapters.sdk.endpoint_types import (
    CLI_ENDPOINT_FIELDS,
    COMMON_ENDPOINT_FIELDS,
    MCP_ENDPOINT_FIELDS,
)

from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .types import StackemicDiagnostic

ADAPTER_ENDPOINT_FIELDS = {"cli": CLI_ENDPOINT_FIELDS, "mcp": MCP_ENDPOINT_FIELDS}
_NATIVE_FIELDS = (CLI_ENDPOINT_FIELDS | MCP_ENDPOINT_FIELDS) - COMMON_ENDPOINT_FIELDS


def check_endpoint_dictionaries(
    context: ReconciledDocument | ProjectAnalysis,
) -> list[StackemicDiagnostic]:
    """Flag unknown keys and adapter-native keys in literal endpoint dictionaries.

    Only dictionary literals passed as ``endpoints``, ``common``, or ``extend``
    to ``typer.application`` and ``fastmcp.server`` are inspected; any other
    expression is left alone.
    """

    source = context.source
    diagnostics: list[StackemicDiagnostic] = []
    for dictionary in source.endpoint_dictionaries:
        accepted = ADAPTER_ENDPOINT_FIELDS[dictionary.adapter]
        for key in dictionary.keys:
            if dictionary.layer == "common":
                if key.name in COMMON_ENDPOINT_FIELDS:
                    continue
                if key.name in _NATIVE_FIELDS:
                    diagnostics.append(
                        StackemicDiagnostic(
                            code="STACKEMIC_ENDPOINT_DICT_NATIVE_IN_COMMON",
                            message=(
                                f"'{key.name}' is native to one adapter and cannot be used "
                                "in 'common'. Put it in that adapter's 'extend'."
                            ),
                            severity="error",
                            range=key.range,
                        )
                    )
                    continue
            elif key.name in accepted:
                continue
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_ENDPOINT_DICT_UNKNOWN_KEY",
                    message=f"Unknown endpoint option '{key.name}'.",
                    severity="error",
                    range=key.range,
                )
            )
    return diagnostics
