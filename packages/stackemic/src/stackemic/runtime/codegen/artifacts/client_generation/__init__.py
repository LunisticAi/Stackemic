"""Client artifact generation boundary."""

from .artifact_service import (
    build_model_catalog,
    build_openapi_payload,
    build_router_payload,
    build_stack_catalog,
)
from .artifacts_contract import assert_strict_artifact_v3
from .generator import ClientGenerationOptions, generate_typescript
from .schema_export import export_normalized_schema

__all__ = [
    "build_openapi_payload",
    "build_model_catalog",
    "build_router_payload",
    "build_stack_catalog",
    "assert_strict_artifact_v3",
    "ClientGenerationOptions",
    "generate_typescript",
    "export_normalized_schema",
]
