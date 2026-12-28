from __future__ import annotations

from pathlib import Path


def test_runtime_path_has_no_manifest_env_dependency():
    runtime_file = Path("packages/stackemic/src/stackemic/runtime/codegen/artifacts/cache.py")
    stackemic_runtime = Path("packages/stackemic/src/stackemic/runtime/stackemic.py")
    parser_file = Path("packages/stackemic/src/stackemic/tooling/parser.py")
    dispatch_file = Path("packages/stackemic/src/stackemic/tooling/dispatch.py")
    cache_file = Path("packages/stackemic/src/stackemic/runtime/codegen/catalog/cache.py")
    ts_types_file = Path("packages/clients/typescript/src/types.ts")
    doctor_file = Path("packages/stackemic/src/stackemic/tooling/commands/doctor.py")

    runtime_source = runtime_file.read_text(encoding="utf-8")
    stackemic_source = stackemic_runtime.read_text(encoding="utf-8")
    parser_source = parser_file.read_text(encoding="utf-8")
    dispatch_source = dispatch_file.read_text(encoding="utf-8")
    cache_source = cache_file.read_text(encoding="utf-8")
    ts_types_source = ts_types_file.read_text(encoding="utf-8")
    doctor_source = doctor_file.read_text(encoding="utf-8")

    assert "STACKEMIC_MANIFEST" not in runtime_source
    assert "_resolve_manifest_path" not in runtime_source
    assert "STACKEMIC_MANIFEST" not in stackemic_source
    assert 'sub.add_parser("project"' not in parser_source
    assert "Path to project config JSON" not in parser_source
    assert 'args.command == "project"' not in dispatch_source
    assert 'doctor_parser.add_argument("--config"' not in parser_source
    assert "resolve_legacy_manifest_path" not in cache_source
    assert '"manifest"' not in cache_source
    assert "def get_project_cache_dir(" not in cache_source
    assert "manifest:" not in ts_types_source
    assert "_load_project_config" not in doctor_source
    assert "_route_rows_from_config" not in doctor_source
    assert '"--config"' not in doctor_source


def test_tool_install_project_argument_does_not_restore_legacy_project_command():
    from stackemic.tooling.parser import build_parser

    parser = build_parser()
    args = parser.parse_args(["tool", "mcp", "install", "."])
    assert args.command == "tool"
    assert args.tool_command == "mcp"
    assert args.tool_args == ["install", "."]


def test_parser_exposes_init_without_restoring_legacy_project_manifest():
    from stackemic.tooling.parser import build_parser

    args = build_parser().parse_args(["init", "--no-install", "--yes"])
    assert args.command == "init"
    assert args.path == "."
