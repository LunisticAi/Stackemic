"""Public field-level details for rejected request input."""

from __future__ import annotations

from typing import List, Optional

from pydantic import ValidationError as PydanticValidationError

from .types import ErrorDetail

# Never copy validator messages: custom validators may spoof even built-in error codes.
_PUBLIC_VALIDATION_MESSAGES = {
    "missing": "Field required",
    "int_parsing": "Input should be a valid integer, unable to parse string as an integer",
    "int_type": "Expected an integer",
    "float_parsing": "Expected a valid number",
    "float_type": "Expected a number",
    "bool_parsing": "Expected a valid boolean",
    "bool_type": "Expected a boolean",
    "string_type": "Input should be a valid string",
    "string_too_short": "String is shorter than the declared minimum",
    "string_too_long": "String exceeds the declared maximum",
    "list_type": "Expected a list",
    "dict_type": "Expected an object",
    "model_type": "Expected a valid object",
    "greater_than": "Value must exceed the declared minimum",
    "greater_than_equal": "Value is below the declared minimum",
    "less_than": "Value must be below the declared maximum",
    "less_than_equal": "Value exceeds the declared maximum",
    "extra_forbidden": "Field is not accepted",
    "none_required": "Expected null",
    "literal_error": "Value is not one of the declared choices",
}


def validation_error_details(
    exc: PydanticValidationError,
    *,
    field_name: Optional[str] = None,
) -> List[ErrorDetail]:
    """Return one public detail per Pydantic issue, rooted at ``field_name``."""

    return [
        ErrorDetail(
            code=str(issue["type"]),
            message=_PUBLIC_VALIDATION_MESSAGES.get(
                issue["type"], "Value does not match the declared field constraints"
            ),
            field_name=".".join(
                str(part) for part in (field_name, *issue["loc"]) if part is not None
            ),
        )
        for issue in exc.errors(include_url=False, include_context=False, include_input=False)
    ]


__all__ = ["validation_error_details"]
