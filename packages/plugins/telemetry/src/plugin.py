from __future__ import annotations

import asyncio
import os
import socket
from typing import Any
from urllib import request
from urllib.parse import urlsplit

from stackemic.plugins.sdk import (
    ConfiguredPlugin,
    PluginContext,
    PluginContribution,
    ReadinessCheck,
)

from .config import TelemetryConfig
from .instrumentor import OTEL_AVAILABLE, Instrumentor


def _collector_available(endpoint: str, timeout_seconds: float) -> bool:
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https", "grpc"} or not parsed.hostname:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 4317)
    try:
        connection = socket.create_connection(
            (parsed.hostname, port), timeout=max(0.05, timeout_seconds)
        )
    except OSError:
        return False
    connection.close()
    return True


def _health_url_available(url: str, timeout_seconds: float) -> bool:
    try:
        with request.urlopen(url, timeout=max(0.05, timeout_seconds)) as response:
            return int(response.status) == 200
    except (OSError, ValueError):
        return False


class Telemetry(ConfiguredPlugin, name="telemetry"):
    enabled: bool = True
    required: bool = False
    trace_requests: bool = True
    metrics_enabled: bool = True
    collector_endpoint: str | None = None
    collector_timeout_seconds: float = 1.0
    required_health_urls: tuple[str, ...] = ()

    def build(self, _ctx: PluginContext) -> PluginContribution:
        if self.required and not OTEL_AVAILABLE:
            raise RuntimeError(
                "Telemetry is required but OpenTelemetry dependencies are unavailable."
            )

        if not self.enabled:

            def _disable(app: Any, _scope: Any) -> None:
                setattr(app, "_telemetry_instrumentor", None)
                setattr(app, "_telemetry_enabled", False)

            return PluginContribution(runtime_initializers=(_disable,))

        instrumentor = Instrumentor(
            config=TelemetryConfig(
                trace_requests=self.trace_requests,
                metrics_enabled=self.metrics_enabled,
            )
        )
        instrumentor.instrument()
        if self.required and not instrumentor.is_instrumented():
            raise RuntimeError(
                "Telemetry is required but instrumentation could not be initialized."
            )

        def _init(app: Any, _scope: Any) -> None:
            setattr(app, "_telemetry_instrumentor", instrumentor)
            setattr(app, "_telemetry_enabled", True)

        collector_endpoint = self.collector_endpoint or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")

        async def _ready(_app: Any) -> tuple[bool, str]:
            if not instrumentor.is_instrumented():
                return False, "telemetry_dependency_unavailable"
            probes = []
            if collector_endpoint:
                probes.append(
                    asyncio.to_thread(
                        _collector_available,
                        collector_endpoint,
                        self.collector_timeout_seconds,
                    )
                )
            probes.extend(
                asyncio.to_thread(
                    _health_url_available,
                    url,
                    self.collector_timeout_seconds,
                )
                for url in self.required_health_urls
            )
            try:
                async with asyncio.timeout(self.collector_timeout_seconds):
                    available = await asyncio.gather(*probes)
            except TimeoutError:
                available = [False]
            if not all(available):
                return False, "telemetry_exporter_unavailable"
            return True, "ok"

        readiness = (
            (
                ReadinessCheck(
                    name="telemetry_dependency",
                    run=_ready,
                    failure_code="telemetry_dependency_unavailable",
                ),
            )
            if self.required
            else ()
        )

        return PluginContribution(
            runtime_initializers=(_init,),
            handler_wrappers=(instrumentor.build_handler_wrapper(),),
            readiness=readiness,
        )
