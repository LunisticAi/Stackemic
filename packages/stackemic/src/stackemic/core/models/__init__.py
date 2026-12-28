"""
Stackemic Models - BaseModel and HTTP decorators.
"""

from .accumulator import AccumulatorModel
from .base import BaseModel
from .decorators import (
    DELETE,
    GET,
    OPTIONS,
    PATCH,
    POST,
    PUT,
    STREAM,
    TRACE,
    UPDATE,
    EndpointDoc,
    ExternalDocs,
    job,
    network,
    watch,
)
from .enums import extract_enums, validate_enum_value
from .fields import (
    extract_fields,
    extract_raw_fields,
)

# Canonical alias
StackemicModel = BaseModel

__all__ = [
    # Base model
    "BaseModel",
    "AccumulatorModel",
    "StackemicModel",
    # Decorators
    "EndpointDoc",
    "ExternalDocs",
    "GET",
    "POST",
    "PATCH",
    "PUT",
    "DELETE",
    "OPTIONS",
    "STREAM",
    "TRACE",
    "UPDATE",
    "job",
    "network",
    "watch",
    # Field utilities
    "extract_fields",
    "extract_raw_fields",
    # Enum utilities
    "extract_enums",
    "validate_enum_value",
]
