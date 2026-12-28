from __future__ import annotations

from stackemic.runtime.codegen.artifacts.client_generation.export.openapi_payload import (
    build_openapi_payload as _generate_openapi,
)

generate_openapi_document = _generate_openapi

__all__ = ["_generate_openapi", "generate_openapi_document"]
