"""Canonical endpoint ownership and state namespace identity."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping

from .tenancy import current_tenant


@dataclass(frozen=True)
class EndpointOwnership:
    project_key: str
    application_id: str
    endpoint_id: str
    tenant_id: str | None = None
    workspace_id: str | None = None
    principal_id: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "project_key": self.project_key,
            "application_id": self.application_id,
            "endpoint_id": self.endpoint_id,
            "tenant_id": self.tenant_id,
            "workspace_id": self.workspace_id,
            "principal_id": self.principal_id,
        }

    def state_key(self, *parts: Any, prefix: str = "stackemic") -> str:
        payload = [self.to_dict(), [str(part) for part in parts]]
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return f"{prefix}:{digest}"


def resolve_endpoint_ownership(
    *, app: Any, route_spec: Any, state: Mapping[str, Any], request: Any = None
) -> EndpointOwnership:
    project_ref = getattr(app, "runtime_project_ref", None)
    transport_state = getattr(request, "state", None)
    user = getattr(transport_state, "user", None)
    return EndpointOwnership(
        project_key=str(
            getattr(project_ref, "key", "")
            or getattr(app, "project_key", "")
            or getattr(app, "name", "")
            or "root"
        ),
        application_id=str(getattr(route_spec, "application_id", "") or "root"),
        endpoint_id=str(getattr(route_spec, "id", "") or "unknown"),
        tenant_id=_identity(
            state.get("tenant_id")
            or current_tenant()
            or getattr(transport_state, "tenant_id", None)
        ),
        workspace_id=_identity(
            state.get("workspace_id") or getattr(transport_state, "workspace_id", None)
        ),
        principal_id=_identity(
            state.get("principal_id")
            or getattr(transport_state, "principal_id", None)
            or getattr(user, "id", None)
        ),
    )


def _identity(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


__all__ = ["EndpointOwnership", "resolve_endpoint_ownership"]
