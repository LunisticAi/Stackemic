from __future__ import annotations

import ast
import importlib
from pathlib import Path

from stackemic.tooling.commands import catalog
from stackemic.tooling.commands.catalog import discovery, render


def test_catalog_discovery_exports() -> None:
    assert hasattr(discovery, "_collect_model_catalog")
    assert hasattr(discovery, "_collect_stack_catalog")


def test_catalog_renderer_exports() -> None:
    assert hasattr(render, "_generate_openapi")
    assert hasattr(render, "generate_json_for_stack")
    assert hasattr(render, "generate_markdown_for_stack")


def test_catalog_package_entry_exports() -> None:
    assert hasattr(catalog, "_collect_model_catalog")
    assert hasattr(catalog, "_generate_openapi")
    assert not hasattr(catalog, "generate_runtime_artifacts")


def test_artifact_service_no_longer_imports_catalog_artifacts_module() -> None:
    source = (
        Path(__file__).resolve().parents[4]
        / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/artifact_service.py"
    ).read_text(encoding="utf-8")
    assert "tooling.commands.catalog.artifacts" not in source


def _iter_export_module_paths() -> list[Path]:
    export_root = (
        Path(__file__).resolve().parents[2] / "src" / "stackemic" / "features" / "client" / "export"
    )
    return [
        path for path in export_root.glob("*.py") if path.name != "__init__.py" and path.is_file()
    ]


def test_export_modules_do_not_import_tooling_commands() -> None:
    for path in _iter_export_module_paths():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("stackemic.tooling.commands"), (
                    f"{path} imports command package via {node.module}"
                )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("stackemic.tooling.commands"), (
                        f"{path} imports command package via {alias.name}"
                    )


def test_schema_export_and_catalog_import_without_cycle() -> None:
    schema_export = importlib.import_module(
        "stackemic.runtime.codegen.artifacts.client_generation.schema_export"
    )
    catalog_module = importlib.import_module("stackemic.tooling.commands.catalog")
    assert hasattr(schema_export, "generate_client_artifacts")
    assert not hasattr(catalog_module, "generate_runtime_artifacts")
