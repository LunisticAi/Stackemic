from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import Mock


def test_package_exposes_telemetry_plugin() -> None:
    spec = importlib.util.find_spec("stackemic.plugins.telemetry")
    assert spec is not None
    assert spec.origin is not None
    assert '"Telemetry"' in Path(spec.origin).read_text(encoding="utf-8")


def test_package_does_not_expose_legacy_instrumentor() -> None:
    telemetry_module = importlib.import_module("stackemic.plugins.telemetry")
    legacy_name = "Stackemic" + "Instrumentor"
    assert not hasattr(telemetry_module, legacy_name)


def test_isolated_plugin_import_does_not_require_starlette_adapter() -> None:
    package_root = Path(__file__).resolve().parents[1]
    core_root = package_root.parents[1] / "stackemic" / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(core_root), str(package_root / "src")])

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from stackemic.plugins.telemetry.instrumentor import Instrumentor; "
            "assert Instrumentor",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=package_root,
    )

    assert result.returncode == 0, result.stderr


def test_plugin_entry_point_imports_from_declared_target() -> None:
    package_root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((package_root / "pyproject.toml").read_text())
    target = pyproject["project"]["entry-points"]["stackemic.plugins"]["telemetry"]
    module_name, attribute = target.split(":", 1)

    module = importlib.import_module(module_name)

    assert getattr(module, attribute) is not None


def test_required_collector_probe_uses_bounded_endpoint_connection(monkeypatch) -> None:
    plugin = importlib.import_module("stackemic.plugins.telemetry.plugin")
    connection = Mock()
    connect = Mock(return_value=connection)
    monkeypatch.setattr(plugin.socket, "create_connection", connect)

    assert plugin._collector_available("http://collector.internal:4317", 0.25) is True
    connect.assert_called_once_with(("collector.internal", 4317), timeout=0.25)
    connection.close.assert_called_once_with()


def test_required_collector_probe_fails_closed_for_invalid_endpoint() -> None:
    plugin = importlib.import_module("stackemic.plugins.telemetry.plugin")

    assert plugin._collector_available("not-an-endpoint", 0.25) is False


def test_required_exporter_health_probe_requires_http_200(monkeypatch) -> None:
    plugin = importlib.import_module("stackemic.plugins.telemetry.plugin")
    response = Mock()
    response.status = 200
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(plugin.request, "urlopen", Mock(return_value=response))

    assert plugin._health_url_available("http://tempo:3200/ready", 0.25) is True
