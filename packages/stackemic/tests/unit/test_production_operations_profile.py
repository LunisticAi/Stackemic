from __future__ import annotations

import json
import logging
from pathlib import Path

import yaml
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from examples.production_baseline.src.production_baseline.observability import JsonFormatter

ROOT = Path(__file__).resolve().parents[4]
PACKAGE = ROOT / "examples/production_baseline/src/production_baseline"


def test_production_baseline_wires_structured_otel_profile() -> None:
    app = (PACKAGE / "app.py").read_text(encoding="utf-8")
    bootstrap = (PACKAGE / "observability.py").read_text(encoding="utf-8")

    assert "configure_observability()" in app
    assert "required=True" in app
    assert "collector_endpoint=" in app
    assert "OpenTelemetryMiddleware(api.app)" in app
    assert "OTLPSpanExporter" in bootstrap
    assert "OTLPMetricExporter" in bootstrap
    assert "JsonFormatter" in bootstrap
    assert "request_id" in bootstrap


def test_structured_formatter_preserves_operational_correlation_fields() -> None:
    record = logging.LogRecord(
        "stackemic.request",
        logging.ERROR,
        __file__,
        1,
        "failed",
        (),
        None,
    )
    record.request_id = "request-1"
    record.route_id = "route-1"
    record.duration_ms = 12.5

    span = NonRecordingSpan(
        SpanContext(
            trace_id=1,
            span_id=2,
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
    )
    with trace.use_span(span, end_on_exit=False):
        payload = json.loads(JsonFormatter().format(record))

    assert payload["request_id"] == "request-1"
    assert payload["route_id"] == "route-1"
    assert payload["duration_ms"] == 12.5
    assert payload["trace_id"] == "00000000000000000000000000000001"
    assert payload["span_id"] == "0000000000000002"


def test_observability_configs_are_executable_and_connected() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert {"otel-collector", "prometheus", "grafana"} <= set(services)
    assert "profiles" not in services["otel-collector"]
    assert "profiles" not in services["tempo"]
    assert services["backup-scheduler"]["profiles"] == ["disaster-recovery"]
    assert services["backup-uploader"]["profiles"] == ["disaster-recovery"]
    assert services["backup-metrics"]["profiles"] == ["disaster-recovery"]
    assert "healthcheck" in services["backup-scheduler"]
    assert "healthcheck" in services["backup-uploader"]
    assert "healthcheck" in services["backup-metrics"]
    backup_command = services["backup-uploader"]["command"][0]
    assert "set -eu" in backup_command
    assert "--sse aws:kms" in backup_command
    assert "put-bucket-lifecycle-configuration" in backup_command
    assert "get-bucket-versioning" in backup_command
    assert "generate-data-key-without-plaintext" in backup_command
    assert "head-object" in backup_command
    assert "offhost.timestamp" in backup_command
    assert 'test "$$actual_sha" != "$$expected_sha"' in backup_command
    assert 'touch "$$marker"' in backup_command
    assert "latest-local-receipt" in backup_command
    assert "refusing invalid local retention pointer" in backup_command
    assert "quarantining invalid backup pair" in backup_command
    assert 'rm -f "$$backup" "$$receipt" "$$marker"' not in backup_command
    assert (ROOT / "deploy/backup-lifecycle.json").exists()
    assert "ALERTMANAGER_WEBHOOK_URL" in services["alertmanager"]["environment"]
    for service_name in (
        "otel-collector",
        "prometheus",
        "alertmanager",
        "tempo",
        "grafana",
        "backup-uploader",
    ):
        assert "@sha256:" in services[service_name]["image"]

    collector = yaml.safe_load(
        (ROOT / "deploy/observability/otel-collector.yaml").read_text(encoding="utf-8")
    )
    assert {"traces", "metrics"} <= set(collector["service"]["pipelines"])
    prometheus = yaml.safe_load(
        (ROOT / "deploy/observability/prometheus.yml").read_text(encoding="utf-8")
    )
    assert "backup-metrics:9101" in str(prometheus["scrape_configs"])
    alerts = yaml.safe_load(
        (ROOT / "deploy/observability/stackemic-alerts.yml").read_text(encoding="utf-8")
    )
    names = {rule["alert"] for group in alerts["groups"] for rule in group["rules"]}
    assert {
        "StackemicAvailabilityBurn",
        "StackemicErrorBudgetBurn",
        "StackemicLatencySLO",
        "StackemicLocalBackupTooOld",
        "StackemicOffhostBackupTooOld",
    } <= names
    backup_alerts = [
        rule
        for group in alerts["groups"]
        for rule in group["rules"]
        if rule["alert"].startswith("Stackemic") and "BackupTooOld" in rule["alert"]
    ]
    assert all(rule["labels"]["severity"] == "page" for rule in backup_alerts)
    assert all("780" in rule["expr"] for rule in backup_alerts)
    assert all(rule["for"] == "1m" for rule in backup_alerts)
    dashboard = json.loads(
        (ROOT / "deploy/observability/grafana/stackemic.json").read_text(encoding="utf-8")
    )
    assert dashboard["title"] == "Stackemic Production SLOs"
    assert len(dashboard["panels"]) >= 3


def test_incident_and_disaster_recovery_policy_is_complete() -> None:
    incident = (ROOT / "docs/user/09-operate/03-production.md").read_text(encoding="utf-8")
    postmortem = (ROOT / "docs/developer/03-operations/04-postmortems.md").read_text(
        encoding="utf-8"
    )
    for required in (
        "99.9%",
        "RTO",
        "RPO",
        "escalation",
        "rollback",
        "off-host",
        "encryption",
        "restore drill",
        "stackemic_backup_age_seconds",
        "13 minutes",
        "restore_drill.py",
        "get-bucket-versioning",
    ):
        assert required.lower() in incident.lower()
    assert "Timeline" in postmortem
    assert "Root cause" in postmortem
    assert "Corrective actions" in postmortem


def test_container_baseline_runs_isolated_restore_drill() -> None:
    exercise = (ROOT / "deploy/exercise_container_baseline.sh").read_text(encoding="utf-8")
    assert "restore_drill.py" in exercise
    assert "restore-drill.json" in exercise
