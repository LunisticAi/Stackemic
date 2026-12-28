from __future__ import annotations

import importlib

import pytest


def test_root_surface_has_no_session_factories() -> None:
    import stackemic

    assert not hasattr(stackemic, "sqlite_session_factory")
    assert not hasattr(stackemic, "sqlalchemy_session_factory")


def test_no_legacy_starlette_response_exports() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic_starlette")


def test_tooling_cli_exports_are_tight() -> None:
    cli = importlib.import_module("stackemic.tooling.cli")
    assert cli.__all__ == ["main"]


def test_no_legacy_imports_for_database_helpers() -> None:
    with pytest.raises(ImportError):
        importlib.import_module("stackemic.sqlite_session_factory")

    with pytest.raises(ImportError):
        importlib.import_module("stackemic." + "bootstrap.sqlite_session_factory")

    with pytest.raises(ImportError):
        importlib.import_module("stackemic.sqlalchemy_session_factory")


def test_removed_legacy_surfaces() -> None:
    with pytest.raises(ImportError):
        importlib.import_module("stackemic.bootstrap")

    with pytest.raises(ImportError):
        importlib.import_module("stackemic.bootstrap.schema")

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.fields")

    with pytest.raises(ImportError):
        removed_schema_import = " ".join(("from stackemic import", "initialize_schema"))
        exec(removed_schema_import, {})

    with pytest.raises(ImportError):
        exec("from stackemic.databases import " + "SQLAlchemy", {})


def test_stackemic_class_no_longer_exposes_legacy_build_app_helper() -> None:
    import stackemic

    assert not hasattr(stackemic.Stackemic, "_build_app")
