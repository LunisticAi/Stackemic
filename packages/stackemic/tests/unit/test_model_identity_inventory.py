from __future__ import annotations

import ast
from pathlib import Path

EXCLUDED_IDENTITY_AUDIT_FILES = {
    "packages/stackemic/tests/unit/test_base_model_fail_fast.py",
    "packages/stackemic/tests/unit/test_model_identity_contract.py",
}


def _iter_py_files(root: Path):
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        yield path


def _node_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _node_name(node.value)
    return None


def test_model_identity_inventory():
    repo_root = Path(__file__).resolve().parents[4]
    src_root = repo_root / "stackemic" / "src"
    tests_root = repo_root / "stackemic" / "tests"
    root_tests = repo_root / "tests"

    service_model_usage: list[str] = []
    non_default_identity_without_explicit_base: list[str] = []

    def visit_file(path: Path):
        rel = path.relative_to(repo_root).as_posix()
        if rel in EXCLUDED_IDENTITY_AUDIT_FILES:
            return
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        stack: list[str] = []

        class Visitor(ast.NodeVisitor):
            def visit_ClassDef(self, node: ast.ClassDef):  # noqa: N802
                stack.append(node.name)
                qualname = ".".join(stack)
                fq = f"{rel}::{qualname}"

                base_names = {_node_name(base) for base in node.bases}
                if "ServiceModel" in base_names:
                    service_model_usage.append(fq)

                local_annotations = {
                    n.target.id: n.annotation
                    for n in node.body
                    if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
                }

                if (
                    rel.startswith("stackemic/src")
                    and "BaseModel" in base_names
                    and "id" in local_annotations
                    and _node_name(local_annotations["id"]) != "int"
                ):
                    non_default_identity_without_explicit_base.append(fq)

                self.generic_visit(node)
                stack.pop()

        Visitor().visit(tree)

    for file_path in _iter_py_files(src_root):
        visit_file(file_path)
    for file_path in _iter_py_files(tests_root):
        visit_file(file_path)
    for file_path in _iter_py_files(root_tests):
        visit_file(file_path)

    service_model_usage.sort()
    non_default_identity_without_explicit_base.sort()

    details = (
        "BaseModel contract inventory failed.\n"
        f"ServiceModel usage found: {service_model_usage}\n"
        "Non-default identity without explicit custom base hierarchy: "
        f"{non_default_identity_without_explicit_base}"
    )

    assert not service_model_usage, details
    assert not non_default_identity_without_explicit_base, details
