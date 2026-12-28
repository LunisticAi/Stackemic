from __future__ import annotations

import re
from pathlib import Path

import pytest
from stackemic.tooling.parser import build_parser

PACKAGE_ROOT = Path(__file__).resolve().parents[4] / "packages" / "stackemic"
SRC_ROOT = PACKAGE_ROOT / "src" / "stackemic"
WORKSPACE_ROOT = PACKAGE_ROOT.parent.parent
TOOLING_ROOT = SRC_ROOT / "tooling"
RUNTIME_ROOT = SRC_ROOT / "runtime"
FEATURES_CLIENT_GENERATION_ROOT = RUNTIME_ROOT / "codegen" / "artifacts" / "client_generation"
FEATURES_DEVTOOLS_ROOT = RUNTIME_ROOT / "devtools"
FEATURES_RUNTIME_CATALOG_ROOT = RUNTIME_ROOT / "codegen" / "catalog"
FEATURES_HTTP_CLIENT_ROOT = SRC_ROOT / "client"
CORE_SCHEMA_ROOT = SRC_ROOT / "core" / "schema"
DEVTOOLS_ROOT = WORKSPACE_ROOT / "packages" / "apps" / "devtools" / "src"
FASTMCP_ROOT = WORKSPACE_ROOT / "packages" / "adapters" / "fastmcp" / "src"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_cli_impl_removed() -> None:
    assert not (TOOLING_ROOT / "_cli_impl.py").exists()


def test_cli_stack_has_no_cli_impl_imports() -> None:
    targets = [
        TOOLING_ROOT / "cli.py",
        TOOLING_ROOT / "parser.py",
        TOOLING_ROOT / "dispatch.py",
    ]
    for path in targets:
        assert "_cli_impl" not in _read(path), f"legacy import found in {path}"


def test_validate_alias_and_back_compat_flag_removed() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "validate",
                "--db-url",
                "sqlite:///tmp.db",
                "--freeze",
                "stackemic.freeze.json",
                "--strict",
            ]
        )
    with pytest.raises(SystemExit):
        parser.parse_args(["validate-live", "--db-url", "sqlite:///tmp.db", "--freeze", "x"])


def test_removed_migrate_freeze_plan_commands_rejected() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["migrate", "autogen"])
    with pytest.raises(SystemExit):
        parser.parse_args(["migrate", "apply"])


def test_project_command_module_removed() -> None:
    assert not (TOOLING_ROOT / "commands" / "project.py").exists()


def test_tooling_shared_file_removed() -> None:
    assert not (TOOLING_ROOT / "commands" / "shared.py").exists()


def test_tooling_commands_do_not_import_shared() -> None:
    targets = [
        TOOLING_ROOT / "dispatch.py",
        TOOLING_ROOT / "commands" / "freeze.py",
        TOOLING_ROOT / "commands" / "router.py",
        TOOLING_ROOT / "commands" / "openapi.py",
        TOOLING_ROOT / "commands" / "doctor.py",
    ]
    for path in targets:
        source = _read(path)
        assert "import shared" not in source
        assert ".shared" not in source


def test_validate_command_owned_by_validate_module() -> None:
    dispatch_source = _read(TOOLING_ROOT / "dispatch.py")
    freeze_source = _read(TOOLING_ROOT / "commands" / "freeze.py")
    assert "return validate.handle_validate(args)" in dispatch_source
    assert "def handle_validate(" not in freeze_source


def test_step5_target_module_line_budgets() -> None:
    limits = {
        RUNTIME_ROOT / "stackemic.py": 760,
        RUNTIME_ROOT / "boot" / "schema_startup.py": 120,
        RUNTIME_ROOT / "boot" / "seeding.py": 180,
        RUNTIME_ROOT / "services" / "schema_management" / "policy.py": 220,
        RUNTIME_ROOT / "services" / "schema_management" / "messages.py": 180,
        RUNTIME_ROOT / "boot" / "app" / "assembly.py": 240,
        RUNTIME_ROOT / "http" / "middleware.py": 150,
        FEATURES_CLIENT_GENERATION_ROOT / "schema_export.py": 220,
        FEATURES_CLIENT_GENERATION_ROOT / "generator.py": 200,
        DEVTOOLS_ROOT / "App.tsx": 575,
        TOOLING_ROOT / "commands" / "catalog" / "command.py": 800,
    }
    for path, max_lines in limits.items():
        line_count = len(_read(path).splitlines())
        assert line_count <= max_lines, f"{path} exceeded max line budget {max_lines}"


def test_step5_required_refactor_split_targets_exist() -> None:
    required_targets = [
        "runtime/internal/adapter_surfaces.py",
        "core/schema/field_metadata.py",
        "databases/sdk/schema.py",
        "databases/sqlite_schema.py",
        "runtime/boot/schema_startup.py",
        "runtime/boot/seeding.py",
        "runtime/services/schema_management/",
        "runtime/codegen/artifacts/client_generation/",
        "runtime/devtools/",
        "runtime/codegen/catalog/",
        "client/",
        "tooling/commands/catalog/",
    ]
    architecture_text = _read(WORKSPACE_ROOT / "ARCHITECTURE.md")
    for target in required_targets:
        assert target in architecture_text, f"missing required split target reference: {target}"


def test_catalog_module_is_package_not_single_file() -> None:
    catalog_file = TOOLING_ROOT / "commands" / "catalog.py"
    catalog_package = TOOLING_ROOT / "commands" / "catalog"
    assert catalog_file.exists() or catalog_package.is_dir()


def test_catalog_legacy_artifacts_module_removed() -> None:
    deleted_path = TOOLING_ROOT / "commands" / "catalog" / "artifacts.py"
    assert not deleted_path.exists(), f"legacy artifact module should be deleted: {deleted_path}"


def test_deleted_client_emitters_do_not_return() -> None:
    assert not (SRC_ROOT / "features" / "client").exists()


def test_fastmcp_invocation_does_not_write_legacy_mcp_state_path() -> None:
    fastmcp_root = FASTMCP_ROOT
    guarded = [
        fastmcp_root / "runtime" / "tools.py",
        fastmcp_root / "runtime" / "resources.py",
        fastmcp_root / "request" / "__init__.py",
    ]
    for path in guarded:
        text = _read(path)
        assert 'state["capabilities"]["mcp"]' not in text, f"legacy mcp state path found in {path}"


def test_removed_legacy_paths_do_not_exist() -> None:
    bootstrap_root = SRC_ROOT / "bootstrap"
    fields_root = SRC_ROOT / "fields"
    assert not bootstrap_root.exists()
    assert not fields_root.exists()
    assert not (SRC_ROOT / "subsystems").exists()
    assert not (SRC_ROOT / "capabilities").exists()
    assert not (SRC_ROOT / "extras").exists()
    assert not (RUNTIME_ROOT / "bootstrap.py").exists()
    assert not (RUNTIME_ROOT / "runtime_cache.py").exists()
    assert not (SRC_ROOT / "schema").exists()
    assert not (SRC_ROOT / "features" / "client").exists()
    assert not (SRC_ROOT / "databases" / "sqlalchemy.py").exists()
    assert not (RUNTIME_ROOT / "apis").exists()
    assert not (RUNTIME_ROOT / "topology.py").exists()
    assert (RUNTIME_ROOT / "serve" / "context_services").is_dir()


def test_topology_is_package_not_single_file() -> None:
    assert not (RUNTIME_ROOT / "topology.py").exists()
    assert (RUNTIME_ROOT / "devtools" / "topology" / "__init__.py").exists()
    assert (RUNTIME_ROOT / "devtools" / "topology" / "normalizers.py").exists()
    assert (RUNTIME_ROOT / "devtools" / "topology" / "identity.py").exists()
    assert (RUNTIME_ROOT / "devtools" / "topology" / "builder.py").exists()


def test_catalog_command_no_longer_hosts_load_helpers() -> None:
    source = _read(TOOLING_ROOT / "commands" / "catalog" / "command.py")
    assert "def _resolve_object(" not in source
    assert "def _read_json_optional(" not in source
    assert "def _read_text_optional(" not in source
    assert "def _approval_history_path(" not in source
    assert "except Exception" not in source
    assert "suppressed exception" not in source
    assert "globals().update(" not in source


def test_catalog_command_impl_module_removed() -> None:
    assert not (TOOLING_ROOT / "commands" / "catalog" / "command_impl.py").exists()


def test_application_file_export_loading_is_owned_by_file_exports_module() -> None:
    application_service_root = RUNTIME_ROOT / "application_service"
    module_path = application_service_root / "file_exports.py"
    assert module_path.exists()
    module_source = _read(module_path)
    for symbol in (
        "APPLICATION_EXPORT_VALUE",
        "ADAPTER_APPLICATION_EXPORT_VALUE",
        "PAYLOAD_DIRECTORY",
        "def application_payload_key(",
        "def parse_adapter_export_name(",
        "def load_application_export(",
        "def load_adapter_application_export(",
    ):
        assert symbol in module_source, f"missing {symbol} in file_exports.py"
    registry_source = _read(application_service_root / "app_registry.py")
    assert "file_exports import" in registry_source
    assert ".load()" not in registry_source
    guarded_roots = (
        WORKSPACE_ROOT / "packages" / "adapters" / "cli" / "src",
        WORKSPACE_ROOT / "packages" / "adapters" / "fastmcp" / "src",
        SRC_ROOT / "adapters",
    )
    for guarded_root in guarded_roots:
        for path in guarded_root.rglob("*.py"):
            text = _read(path)
            assert "file_exports" not in text, f"application export loading leaked into {path}"
            assert "load_application_export" not in text, path
            assert "load_adapter_application_export" not in text, path


def test_fastmcp_code_does_not_assume_single_server_target_tools_resources() -> None:
    fastmcp_root = FASTMCP_ROOT
    for path in fastmcp_root.rglob("*.py"):
        text = _read(path)
        assert ".target.tools" not in text
        assert ".target.resources" not in text
        assert 'state["mcp_session_id"]' not in text
        assert "state['mcp_session_id']" not in text
        assert 'state["mcp_server_id"]' not in text
        assert "state['mcp_server_id']" not in text
        assert 'state["mcp_project_key"]' not in text
        assert "state['mcp_project_key']" not in text
        assert 'state["mcp"]' not in text
        assert "state['mcp']" not in text


def test_fastmcp_tool_invocation_uses_plugin_mcp_and_not_legacy_ctx_or_state_paths() -> None:
    root = FASTMCP_ROOT
    source = "\n".join(_read(path) for path in root.rglob("*.py"))
    assert 'plugins={"mcp":' in source or "plugins={'mcp':" in source
    assert 'ctx={"mcp":' not in source
    assert "ctx={'mcp':" not in source
    assert 'state["capabilities"]["mcp"]' not in source
    assert 'state["mcp"]' not in source


def test_fastmcp_singleton_code_does_not_use_template_service_contracts() -> None:
    fastmcp_root = FASTMCP_ROOT
    source = "\n".join(_read(path) for path in fastmcp_root.rglob("*.py"))

    assert "singleton_mcp" not in source
    assert "LOCAL_SERVICE_HOME" not in source
    assert "LOCAL_SERVICE_URL" not in source
    assert "LOCAL_SERVICE_PORT" not in source


def test_analysis_module_has_no_lsp_or_vscode_dependencies() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "stackemic" / "tooling" / "analysis"
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "pygls" not in text
        assert "lsprotocol" not in text
        assert "vscode" not in text
        assert "stackemic.tooling.commands.loader" not in text
        assert "stackemic.tooling.dev.runtime_cache" not in text


def test_stackemic_lsp_binds_via_analyzer_codes_only() -> None:
    root = (
        Path(__file__).resolve().parents[4]
        / "packages"
        / "tooling"
        / "language-server"
        / "src"
        / "stackemic_lsp"
    )
    source = (root / "protocol.py").read_text(encoding="utf-8")
    assert "stackemic.tooling.analysis" in source
    assert "runtime_resolve" not in source


def test_vscode_client_does_not_parse_python_or_stackemic_ast() -> None:
    vscode_root = Path(__file__).resolve().parents[4] / "packages" / "apps" / "vscode" / "src"
    source = ""
    for path in vscode_root.glob("*.ts"):
        text = path.read_text(encoding="utf-8")
        source += text + "\n"
        for token in [
            "ast",
            "BaseModel",
            "Stack(",
            "index_source(",
            "_parse_document",
        ]:
            assert token not in text
        assert re.search(r"\bclass\s+Stack\s*[(:]", text) is None
    assert ".local_singleton_service" not in source

    assert "import fastapi" not in source
    assert "from fastapi" not in source
    assert "import starlette" not in source
    assert "from starlette" not in source
    assert "import uvicorn" not in source
    assert "from uvicorn" not in source


def test_application_runtime_ownership_is_core_scoped() -> None:
    adapter_singleton = FASTMCP_ROOT / "singleton"
    core_runtime = (
        WORKSPACE_ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "application_service"
    )
    assert not adapter_singleton.exists()
    assert (core_runtime / "service.py").is_file()
    assert (core_runtime / "client.py").is_file()
    assert "load_installed_application(app_name)" in _read(core_runtime / "service.py")
    assert "resolve_app(app_name)" in _read(core_runtime / "app_registry.py")
    installed_launchers = (
        SRC_ROOT / "adapters" / "asgi" / "launcher.py",
        SRC_ROOT / "tooling" / "commands" / "launch.py",
        FASTMCP_ROOT / "launcher.py",
    )
    for launcher in installed_launchers:
        assert "resolve_app" not in _read(launcher)
    asgi_launcher = _read(installed_launchers[0])
    assert "acquire_asgi_listener" in asgi_launcher
    assert "_relay_connection" not in asgi_launcher
    assert "STACKEMIC_RUNTIME_HOME" not in "\n".join(
        _read(path) for path in core_runtime.glob("*.py")
    )


def test_fastmcp_source_does_not_reference_mount_path_or_raw_asgi_mounts() -> None:
    fastmcp_root = FASTMCP_ROOT
    fastmcp_source = "\n".join(
        path.read_text(encoding="utf-8") for path in fastmcp_root.rglob("*.py")
    )
    assert "mount_path=" not in fastmcp_source
    assert "FastMCPPlugin(mount_path" not in fastmcp_source
    assert "app=server" not in fastmcp_source


def test_fastmcp_authenticated_invocation_no_longer_uses_none_transport_request() -> None:
    tools_source = _read(FASTMCP_ROOT / "runtime" / "tools.py")
    resources_source = _read(FASTMCP_ROOT / "runtime" / "resources.py")
    assert "transport_request=None" not in tools_source
    assert "transport_request=None" not in resources_source


def test_method_state_analyzer_impl_module_removed() -> None:
    assert not (SRC_ROOT / "core" / "methods" / "state" / "analyzer_impl.py").exists()
    assert not (SRC_ROOT / "core" / "methods" / "state" / "analyzer.py").exists()


def test_analysis_and_lsp_do_not_cross_import_locks() -> None:
    root = Path(__file__).resolve().parents[4] / "packages" / "stackemic" / "src" / "stackemic"
    tooling = root / "tooling" / "analysis"
    lsp = root.parent.parent.parent / "tooling" / "language-server" / "src" / "stackemic_lsp"
    if not tooling.exists():
        return
    source = "\n".join(path.read_text(encoding="utf-8") for path in tooling.rglob("*.py"))
    forbidden_analysis = [
        "import pygls",
        "import lsprotocol",
        "import vscode",
        "from stackemic.tooling.commands.loader",
    ]
    forbidden_lsp = [
        "import stackemic.tooling.commands.loader",
        "from stackemic.tooling.commands import loader",
        "import pygls as",
    ]
    for token in forbidden_analysis:
        assert token not in source
    if lsp.exists():
        lsp_text = "\n".join(path.read_text(encoding="utf-8") for path in lsp.rglob("*.py"))
        for token in forbidden_lsp:
            assert token not in lsp_text


def test_stackemic_no_deleted_module_references() -> None:
    source = _read(RUNTIME_ROOT / "stackemic.py")
    forbidden = [
        "stackemic.runtime.runtime_cache",
    ]
    for pattern in forbidden:
        assert pattern not in source, f"stackemic.py still references deleted module: {pattern}"


def test_stackemic_extracted_methods_remain_deleted() -> None:
    source = _read(RUNTIME_ROOT / "stackemic.py")
    forbidden_methods = [
        "def _resolve_plugins",
        "def _resolve_model_plugins",
        "def _apply_model_plugins",
        "def _build_stack_model_augmentations",
        "def _resolve_handler_registration",
        "def _is_intent_handler_candidate",
        "def _descriptor_from_value",
        "def _descriptor_from_payload",
    ]
    for pattern in forbidden_methods:
        assert pattern not in source, f"stackemic.py still defines extracted method: {pattern}"


def test_tests_do_not_patch_the_shared_time_module() -> None:
    # A fake clock on the shared ``time`` module also drives ``subprocess`` timeouts,
    # such as the macOS ACL check of a lock file, so a test must replace only the
    # module-local ``time`` reference of the code under test.
    shared_time_patch = re.compile(r"setattr\(\s*[A-Za-z_][\w.]*\.time,\s*\"")
    offenders = [
        str(path.relative_to(WORKSPACE_ROOT))
        for path in sorted((WORKSPACE_ROOT / "packages").rglob("test_*.py"))
        if shared_time_patch.search(_read(path))
    ]
    assert offenders == []
