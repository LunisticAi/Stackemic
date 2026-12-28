"""The production application: verified schema, required telemetry, token-only access."""

from __future__ import annotations

import os
from pathlib import Path

from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from stackemic import SchemaManagementConfig, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.plugins.telemetry import Telemetry

from production_baseline.auth import SERVICE_TOKEN, service_token_policy
from production_baseline.domains.items.stack import Item
from production_baseline.observability import configure_observability

# The OpenTelemetry providers must exist before the application is assembled.
if os.getenv("STACKEMIC_PRODUCTION_BASELINE_DISABLE_OBSERVABILITY") != "1":
    configure_observability()

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def database_path() -> Path:
    """Return the explicit database file of this deployment."""

    value = os.getenv("STACKEMIC_PRODUCTION_BASELINE_DATABASE", "").strip()
    path = Path(value).expanduser()
    if not value or not path.is_absolute():
        raise ValueError(
            "STACKEMIC_PRODUCTION_BASELINE_DATABASE must be an explicit absolute path."
        )
    return path.resolve()


api = Stackemic(
    "production-baseline",
    stacks=[Item],
    database=SQLite(database_path()),
    adapters=[StarletteAdapter()],
    auth_policy=service_token_policy,
    prefix="/api",
    mode="prod",
    project_root=PROJECT_ROOT,
    schema_management=SchemaManagementConfig(mode="verify"),
    plugins=[
        Telemetry(
            required=True,
            collector_endpoint=os.getenv(
                "OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector:4317"
            ),
            collector_timeout_seconds=0.2,
            required_health_urls=(
                "http://otel-collector:13133/",
                "http://tempo:3200/ready",
            ),
        )
    ],
    runtime_tools={
        "prod": {
            "health": True,
            "devtools": False,
            "loopback": True,
            "tokens": (SERVICE_TOKEN,) if SERVICE_TOKEN else (),
        },
    },
)

app = OpenTelemetryMiddleware(api.app)
