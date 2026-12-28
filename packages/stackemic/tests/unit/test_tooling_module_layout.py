"""Tests for tooling command module layout."""

from pathlib import Path


def test_tooling_command_layout_files_exist() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "stackemic" / "tooling" / "commands"
    for name in [
        "loader.py",
        "catalog",
        "catalog/command.py",
        "catalog/load.py",
        "catalog/normalize.py",
        "generate.py",
        "mcp.py",
        "run.py",
        "validate.py",
    ]:
        assert (root / name).exists(), f"missing {name}"


def test_starlette_internal_package_layout_exists() -> None:
    root = (
        Path(__file__).resolve().parents[4]
        / "packages"
        / "adapters"
        / "starlette"
        / "src"
        / "internal"
    )
    assert root.is_dir()
    assert (root / "__init__.py").exists()


def test_catalog_no_longer_owns_loader_generate_run_symbols() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "stackemic" / "tooling" / "commands"
    catalog_source = (root / "catalog" / "command.py").read_text(encoding="utf-8")
    forbidden = [
        "def _import_stack_and_models(",
        "def _resolve_stack_and_models(",
        "def _normalize_pythonpaths(",
        "def _push_pythonpaths(",
        "def _simple_generate(",
        "def _run_server(",
        "import_stack_and_models =",
        "simple_generate =",
        "run_server =",
    ]
    for token in forbidden:
        assert token not in catalog_source, f"catalog/command.py still owns {token}"


def test_stackemic_tooling_analysis_package_layout_exists() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "stackemic" / "tooling"
    package = root / "analysis"
    assert package.is_dir()
    for name in [
        "analysis_rules.py",
        "code_actions.py",
        "completions.py",
        "config.py",
        "metadata_resolver.py",
        "metadata_types.py",
        "hovers.py",
        "project.py",
        "rules_constellation.py",
        "rules_endpoint.py",
        "rules_model.py",
        "rules_plugin.py",
        "rules_stack.py",
        "semantic_tokens.py",
        "source_index.py",
        "source_types.py",
        "reconciler.py",
        "reconciled_types.py",
        "hovers.py",
        "routes.py",
        "project.py",
        "types.py",
    ]:
        assert (package / name).exists(), f"missing {name}"

    for removed in ["ast_index.py", "runtime_resolve.py", "runtime_worker.py"]:
        assert not (package / removed).exists(), f"legacy file still present: {removed}"
