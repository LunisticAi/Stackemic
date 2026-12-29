from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]


def test_dockerfile_exists_and_uses_project_package_install() -> None:
    dockerfile = ROOT / "deploy" / "Dockerfile"
    assert dockerfile.exists()
    text = dockerfile.read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in text
    assert "COPY packages/ /app/packages/" in text
    assert "uv sync --frozen" in text
    assert "COPY --from=build --chown=10001:10001 /app/.venv/ /app/.venv/" in text


def test_compose_file_uses_readiness_for_container_health() -> None:
    compose_path = ROOT / "deploy" / "docker-compose.yml"
    assert compose_path.exists()
    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = compose.get("services")
    assert isinstance(services, dict)
    assert {
        "stackemic",
        "otel-collector",
        "prometheus",
        "grafana",
        "backup-scheduler",
        "backup-uploader",
        "backup-metrics",
    } <= set(services)

    stackemic_service = services["stackemic"]
    healthcheck = stackemic_service.get("healthcheck")
    assert isinstance(healthcheck, dict)
    health_test = " ".join(healthcheck.get("test", []))
    assert "/app/deploy/container_healthcheck.py" in health_test

    readiness_probe = (ROOT / "deploy/container_healthcheck.py").read_text(encoding="utf-8")
    assert "/_stackemic/ready" in readiness_probe
    assert "/_stackemic/health" not in readiness_probe

    for name in ("backup-scheduler", "backup-uploader", "backup-metrics"):
        assert isinstance(services[name].get("healthcheck"), dict)


def test_example_apps_declare_runtime_tools_baselines() -> None:
    app_file = ROOT / "examples/minimal_app/src/minimal_app/app.py"
    text = app_file.read_text(encoding="utf-8")
    assert 'runtime_tools="dev"' in text

    production_file = ROOT / "examples/production_baseline/src/production_baseline/app.py"
    production_text = production_file.read_text(encoding="utf-8")
    assert 'mode="prod"' in production_text
    assert '"health": True' in production_text
    assert '"devtools": False' in production_text
    assert '"loopback": True' in production_text
