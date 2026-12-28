from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


def _parse_bool(value: str) -> bool:
    return value.lower() in ("true", "1", "yes", "on")


@dataclass
class TelemetryConfig:
    service_name: str = field(default_factory=lambda: os.getenv("OTEL_SERVICE_NAME", "stackemic"))
    service_version: str | None = field(default_factory=lambda: os.getenv("OTEL_SERVICE_VERSION"))
    environment: str | None = field(
        default_factory=lambda: os.getenv("OTEL_DEPLOYMENT_ENVIRONMENT")
    )
    trace_requests: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("STACKEMIC_TRACE_REQUESTS", "true"))
    )
    metrics_enabled: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("STACKEMIC_METRICS_ENABLED", "true"))
    )
    excluded_endpoints: set[str] = field(
        default_factory=lambda: {
            "/_stackemic/health",
            "/_stackemic/ready",
            "/_stackemic/artifacts",
            "/_stackemic/devtools/view",
            "/_stackemic/runtime",
        }
    )
    span_attributes: dict[str, Any] = field(default_factory=dict)

    def should_trace_endpoint(self, path: str) -> bool:
        if not self.trace_requests:
            return False
        for excluded in self.excluded_endpoints:
            if path.startswith(excluded) or path == excluded:
                return False
        return True

    def get_resource_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {"service.name": self.service_name}
        if self.service_version:
            attrs["service.version"] = self.service_version
        if self.environment:
            attrs["deployment.environment"] = self.environment
        attrs.update(self.span_attributes)
        return attrs
