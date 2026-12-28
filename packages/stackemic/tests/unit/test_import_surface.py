from __future__ import annotations

import importlib

import pytest

LEGACY_MODULES = [
    "stackemic.instance",
    "stackemic.cli",
    "stackemic.storage.sqlalchemy",
    "stackemic.telemetry",
    "stackemic.testing",
    "stackemic.dev",
    "stackemic.freeze",
    "stackemic.mixins",
    "stackemic.extras",
]

CANONICAL_MODULES = [
    "stackemic.query",
    "stackemic.storage",
    "stackemic.stream",
    "stackemic.websocket",
    "stackemic.resilience",
    "stackemic.client",
]


def test_legacy_import_surface_is_removed() -> None:
    import stackemic  # noqa: F401

    for module_name in LEGACY_MODULES:
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module_name)


def test_canonical_feature_modules_are_importable() -> None:
    for module_name in CANONICAL_MODULES:
        importlib.import_module(module_name)


def test_inferred_execution_kernel_modules_are_removed() -> None:
    for module_name in (
        "stackemic.core.methods",
        "stackemic.core.execution.pipeline_dispatch",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module_name)


def test_public_service_model_symbol_is_not_exposed() -> None:
    import stackemic as stackemic_module

    with pytest.raises(AttributeError):
        getattr(stackemic_module, "ServiceModel")


def test_legacy_abstract_marker_is_not_required_by_api_docs() -> None:
    importlib.invalidate_caches()
    module = importlib.import_module("stackemic.core.models.__init__")
    assert hasattr(module, "BaseModel")


def test_legacy_sqlalchemy_storage_adapter_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.storage.backends.sqlalchemy")


def test_sqlalchemy_adapter_not_exposed_under_testing() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.tooling.testing.sqlalchemy")


def test_databases_api_exposes_adapter_sdk() -> None:
    databases = importlib.import_module("stackemic.databases")
    assert hasattr(databases, "SQLite")
    assert hasattr(databases, "DatabaseAdapter")
    assert hasattr(databases, "SchemaAdapter")
    assert not hasattr(databases, "DatabaseUrl")
