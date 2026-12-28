from __future__ import annotations

import importlib
from pathlib import Path

import pytest

FIRST_PARTY_PLUGIN_PACKAGES = [
    "audit",
    "auth",
    "caching",
    "events",
    "idempotency",
    "logging",
    "middleware",
    "ratelimit",
    "soft_delete",
    "telemetry",
    "timestamps",
]


def test_features_telemetry_module_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.extras.telemetry")


def test_extras_namespace_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.extras")


def test_capabilities_package_namespace_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.capabilities")


def test_runtime_apis_namespace_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.runtime.apis")


def test_first_party_plugin_packages_exist() -> None:
    root = Path(__file__).resolve().parents[4]
    plugins_root = root / "packages" / "plugins"
    for package_name in FIRST_PARTY_PLUGIN_PACKAGES:
        package_root = plugins_root / package_name
        assert package_root.exists()
        assert (package_root / "pyproject.toml").exists()


def test_client_vite_feature_module_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.extras." + "client.vite")


def test_legacy_plugins_vite_module_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.plugins.vite")
