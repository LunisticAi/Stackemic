from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def _candidate_files() -> list[Path]:
    roots = [
        ROOT / "docs",
        ROOT / "examples",
        ROOT / "packages" / "stackemic" / "src" / "stackemic" / "core" / "stacks",
        ROOT / "packages" / "stackemic" / "src" / "stackemic" / "subsystems" / "client_generation",
        ROOT / "packages" / "stackemic" / "src" / "stackemic" / "subsystems" / "devtools",
        ROOT / "packages" / "stackemic" / "src" / "stackemic" / "tooling",
        ROOT / "packages" / "stackemic" / "tests" / "integration",
        ROOT / "packages" / "stackemic" / "tests" / "unit",
        ROOT / "packages" / "clients" / "typescript" / "src",
        ROOT / "packages" / "clients" / "typescript" / "tests",
    ]
    files: list[Path] = []
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if "/docs/archive/" in path.as_posix() or "/docs/benchmarks/" in path.as_posix():
                continue
            if path.name == Path(__file__).name:
                continue
            if path.suffix not in {".md", ".py", ".ts", ".tsx"}:
                continue
            files.append(path)
    return files


def test_constellation_surface_does_not_use_deprecated_plugin_terms() -> None:
    banned = [
        re.compile("constellation\\s+" + "plugins?", re.IGNORECASE),
        re.compile("plugins?\\s*/\\s*constellation", re.IGNORECASE),
        re.compile("constellation\\s*/\\s*plugins?", re.IGNORECASE),
        re.compile(r"core/stacks/" + "plugin\\.py"),
        re.compile(r"class\s+\w+" + "Plugin\\(Constellation\\)"),
    ]

    violations: list[str] = []
    for path in _candidate_files():
        text = path.read_text(encoding="utf-8")
        for line_number, line in enumerate(text.splitlines(), start=1):
            if any(pattern.search(line) for pattern in banned):
                violations.append(f"{path.relative_to(ROOT)}:{line_number}: {line.strip()}")

    assert violations == []


def _artifact_contract_text(path: Path) -> str:
    source = path.read_text(encoding="utf-8")
    if path.name == "devtools_view_normalization.py":
        # Adapter requirements use real plugin references. Check serialized keys,
        # not local variables or validator arguments holding those references.
        return "\n".join(
            node.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    return source


def test_devtools_terminology_guard_checks_fields_not_plugin_reference_variables(
    tmp_path: Path,
) -> None:
    path = tmp_path / "devtools_view_normalization.py"
    path.write_text("plugin_ids = set(plugins)\nvalidate(plugin_ids=plugin_ids)\n")
    assert "plugin_ids" not in _artifact_contract_text(path)
    path.write_text('payload = {"plugin_ids": []}\n')
    assert "plugin_ids" in _artifact_contract_text(path)


def test_client_artifacts_use_constellation_names() -> None:
    files = [
        ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "codegen"
        / "artifacts"
        / "client_generation"
        / "export"
        / "emit_json.py",
        ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "codegen"
        / "artifacts"
        / "client_generation"
        / "export"
        / "catalog_build.py",
        ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "codegen"
        / "artifacts"
        / "client_generation"
        / "export"
        / "router_annotations.py",
        ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "devtools"
        / "devtools_view_normalization.py",
        ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "tooling"
        / "commands"
        / "router.py",
        ROOT / "packages" / "stackemic" / "src" / "stackemic" / "tooling" / "dev" / "stubs.py",
        ROOT / "packages" / "clients" / "typescript" / "src" / "types.ts",
    ]
    banned = ("plugin" + "_classes", "plugin" + "_ids", "plugin" + "_name")

    violations = [
        f"{path.relative_to(ROOT)} contains {term}"
        for path in files
        for term in banned
        if term in _artifact_contract_text(path)
    ]

    assert violations == []
