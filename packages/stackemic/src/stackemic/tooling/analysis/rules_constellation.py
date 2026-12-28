from __future__ import annotations

import re

from .source_types import SourceMagic
from .types import SourceIndex, SourceRange, StackemicDiagnostic, magic_map

_ALLOWED_TOKENS = {"main", "primary", "primary_name", "primary_table"}
_TEMPLATE_RE = re.compile(r"\{([^{}]+)\}")


def check_constellation_templates(facts: SourceIndex) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    for model in facts.models:
        if not model.is_constellation:
            continue
        magic = magic_map(model)
        table_name = magic.get("__tablename__")
        if table_name is None or not isinstance(table_name.value, str):
            continue
        for token in _TEMPLATE_RE.findall(table_name.value):
            if token not in _ALLOWED_TOKENS:
                diagnostics.append(
                    StackemicDiagnostic(
                        code="STACKEMIC_CONSTELLATION_TEMPLATE_UNKNOWN",
                        message=f"Unknown constellation template '{{{token}}}'",
                        severity="error",
                        range=_placeholder_range(table_name, f"{{{token}}}"),
                    )
                )
    return diagnostics


def _placeholder_range(table_name: SourceMagic, placeholder: str) -> SourceRange:
    """The placeholder in a plain one-line string; the whole value for any other literal."""
    value_range = table_name.value_range
    if value_range is None:
        return table_name.range
    text = str(table_name.value)
    quote = 1
    if (
        value_range.start_line != value_range.end_line
        or value_range.end_col - value_range.start_col != len(text.encode("utf-8")) + 2 * quote
    ):
        return value_range
    start = value_range.start_col + quote + len(text[: text.index(placeholder)].encode("utf-8"))
    return SourceRange(
        path=value_range.path,
        start_line=value_range.start_line,
        start_col=start,
        end_line=value_range.start_line,
        end_col=start + len(placeholder.encode("utf-8")),
    )
