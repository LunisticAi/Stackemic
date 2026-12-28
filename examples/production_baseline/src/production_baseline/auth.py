"""Service-token access policy of the container baseline.

The application has no user accounts, so this policy is the only authority for its routes. An
application with users registers the ``Auth`` plugin instead.
"""

from __future__ import annotations

import hmac
import os

from stackemic.errors import PermissionDeniedError

SERVICE_TOKEN = os.getenv("STACKEMIC_CONTAINER_SMOKE_TOKEN", "").strip()


def service_token_policy(spec: object, request: object, config: object) -> None:
    """Refuse every call that does not carry the deployment's bearer token."""

    del spec, config
    supplied = str(getattr(request, "headers", {}).get("authorization", "")).strip()
    expected = f"Bearer {SERVICE_TOKEN}"
    if not SERVICE_TOKEN or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise PermissionDeniedError("Authentication required")
