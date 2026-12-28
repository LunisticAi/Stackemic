"""Endpoint runtime capability primitives."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Any, Mapping

from stackemic.core.errors import StackemicError

RUNTIME_CAPABILITY_DISABLED_REASON_NOT_CONFIGURED = "not_configured"


class RuntimeCapabilityUnavailable(StackemicError):
    """Raised when an endpoint requires unavailable optional runtime capability."""

    status = 409
    code = "runtime_capability_unavailable"


@dataclass(frozen=True)
class RuntimeCapability:
    """Base runtime capability state."""

    name: str
    enabled: bool
    reason: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def require(self, message: str | None = None) -> "RuntimeCapability":
        if self.enabled:
            return self

        detail = message or f"Runtime capability '{self.name}' unavailable: {self.reason}"
        raise RuntimeCapabilityUnavailable(detail)

    def warn_if_disabled(self, message: str) -> None:
        if not self.enabled:
            warnings.warn(message, RuntimeWarning, stacklevel=2)


@dataclass(frozen=True)
class AuthCapability(RuntimeCapability):
    """Auth-aware runtime capability."""

    current_user: Any | None = None


@dataclass(frozen=True)
class EndpointCapabilities:
    """Capability access object available on every endpoint context."""

    auth: AuthCapability
    vectors: RuntimeCapability = field(
        default_factory=lambda: RuntimeCapability(
            name="vectors",
            enabled=False,
            reason=RUNTIME_CAPABILITY_DISABLED_REASON_NOT_CONFIGURED,
        )
    )
    _extra: Mapping[str, RuntimeCapability] = field(default_factory=dict)

    def get(self, name: str) -> RuntimeCapability:
        """Return known capability by name or disabled default."""
        if name == "auth":
            return self.auth
        if name == "vectors":
            return self.vectors
        value = self._extra.get(name)
        if value is not None:
            return value
        return RuntimeCapability(
            name=name,
            enabled=False,
            reason=RUNTIME_CAPABILITY_DISABLED_REASON_NOT_CONFIGURED,
        )

    def __getattr__(self, name: str) -> RuntimeCapability:
        if name.startswith("_"):
            raise AttributeError(name)
        return self.get(name)


def _mapping_or_none(value: Any) -> dict[str, Any] | None:
    if isinstance(value, Mapping):
        return dict(value)
    return None


def _app_has_runtime_capability(app: Any, name: str) -> bool:
    if app is None:
        return False
    has_capability = getattr(app, "has_runtime_capability", None)
    if callable(has_capability):
        try:
            return bool(has_capability(name))
        except Exception:
            return False
    provided = getattr(app, "provided_runtime_capabilities", ()) or ()
    normalized = {str(value).strip().lower() for value in provided if str(value).strip()}
    return str(name).strip().lower() in normalized


def _app_vector_metadata(app: Any) -> dict[str, Any]:
    configs = getattr(app, "vector_backend_configs", None)
    if not isinstance(configs, Mapping) or not configs:
        return {}
    backends = sorted(str(name) for name in configs.keys() if str(name).strip())
    if len(backends) == 1:
        backend = backends[0]
        metadata: dict[str, Any] = {"backend": backend}
        config = configs.get(backend)
        if isinstance(config, Mapping):
            search_modes = config.get("search_modes")
            if isinstance(search_modes, (list, tuple)):
                metadata["search_modes"] = [str(mode) for mode in search_modes]
        return metadata
    if backends:
        return {"backends": backends}
    return {}


def build_endpoint_capabilities(
    *, execution_request: Any, app: Any | None = None
) -> EndpointCapabilities:
    """Build endpoint capability state from request-scoped metadata."""

    state: Mapping[str, Any] = getattr(execution_request, "state", {})
    if not isinstance(state, Mapping):
        state = {}

    capabilities_payload = state.get("capabilities")
    raw_capabilities = _mapping_or_none(capabilities_payload) or {}
    user = None
    transport_request = getattr(execution_request, "transport_request", None)
    try:
        user = getattr(getattr(transport_request, "state", None), "user", None)
    except Exception:
        user = None

    auth = AuthCapability(
        name="auth",
        enabled=bool(user),
        reason=None if user else RUNTIME_CAPABILITY_DISABLED_REASON_NOT_CONFIGURED,
        current_user=user,
    )

    vectors = RuntimeCapability(
        name="vectors",
        enabled=False,
        reason=RUNTIME_CAPABILITY_DISABLED_REASON_NOT_CONFIGURED,
    )
    if "vectors" not in raw_capabilities and _app_has_runtime_capability(app, "vectors"):
        vectors = RuntimeCapability(
            name="vectors",
            enabled=True,
            reason=None,
            metadata=_app_vector_metadata(app),
        )
    extra: dict[str, RuntimeCapability] = {}
    for name, value in raw_capabilities.items():
        if name == "vectors":
            mapping_value = _mapping_or_none(value)
            if mapping_value is not None:
                vectors = RuntimeCapability(
                    name="vectors",
                    enabled=bool(mapping_value.get("enabled")),
                    reason=(
                        str(mapping_value.get("reason"))
                        if mapping_value.get("reason") is not None
                        else None
                    ),
                    metadata=_mapping_or_none(mapping_value.get("metadata")) or {},
                )
            continue
        mapping_value = _mapping_or_none(value)
        if mapping_value is None:
            extra[name] = RuntimeCapability(
                name=name,
                enabled=False,
                reason=RUNTIME_CAPABILITY_DISABLED_REASON_NOT_CONFIGURED,
            )
            continue
        extra[name] = RuntimeCapability(
            name=name,
            enabled=bool(mapping_value.get("enabled")),
            reason=(
                str(mapping_value.get("reason"))
                if mapping_value.get("reason") is not None
                else None
            ),
            metadata=_mapping_or_none(mapping_value.get("metadata")) or {},
        )

    return EndpointCapabilities(auth=auth, vectors=vectors, _extra=extra)
