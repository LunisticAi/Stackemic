from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...core.errors.codes import (  # noqa: F401
    ARTIFACT_CACHE_INVALID_JSON,
    ARTIFACT_CACHE_INVALID_SHAPE,
    ARTIFACT_CACHE_MISSING,
)

RUNTIME_REGISTRATION_MISSING = "runtime_registration_missing"
RUNTIME_REGISTRATION_INVALID = "runtime_registration_invalid"


@dataclass(frozen=True)
class InternalFailure:
    code: str
    client_error: str
    status: int = 503
    details: dict[str, Any] | None = None


def artifacts_unavailable(code: str, *, details: dict[str, Any] | None = None) -> InternalFailure:
    return InternalFailure(
        code=code, client_error="artifacts_unavailable", status=503, details=details
    )
