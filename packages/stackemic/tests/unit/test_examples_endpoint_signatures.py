"""DX guard: decorated endpoints in examples must declare self first."""

from __future__ import annotations

import ast
from pathlib import Path

HTTP_DECORATORS = {"GET", "POST", "PATCH", "PUT", "DELETE"}
ROOT_VERB_METHODS = {"get", "post", "put", "patch", "delete"}
MODEL_BASES = {"BaseModel", "Stack", "Constellation", "VectorModel", "AccumulatorModel"}
PLAIN_DECORATORS = {"staticmethod", "classmethod", "property"}


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _base_name(node.func)
    return None


def _decorator_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    return None


def test_decorated_example_endpoints_require_self_first() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    examples_dir = repo_root / "examples"
    assert examples_dir.is_dir()
    violations: list[str] = []

    for path in sorted(examples_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            base_names = {_base_name(base) for base in node.bases}
            is_model_class = bool(base_names.intersection(MODEL_BASES))
            for method in node.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decorator_names = {_decorator_name(dec) for dec in method.decorator_list}
                is_decorated_endpoint = bool(decorator_names.intersection(HTTP_DECORATORS))
                is_root_verb_endpoint = method.name in ROOT_VERB_METHODS
                is_private_method = (
                    is_model_class
                    and not method.name.startswith("_")
                    and not decorator_names.intersection(PLAIN_DECORATORS)
                )
                if not (is_decorated_endpoint or is_root_verb_endpoint or is_private_method):
                    continue
                args = method.args.args
                if not args or args[0].arg != "self":
                    relpath = path.relative_to(repo_root)
                    violations.append(f"{relpath}:{method.lineno}::{node.name}.{method.name}")

    assert not violations, (
        "Decorated example endpoint methods must declare `self` first.\n" + "\n".join(violations)
    )


def test_examples_use_stack_subclass_notation() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    examples_dir = repo_root / "examples"
    violations: list[str] = []

    for path in sorted(examples_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                base_names = {_base_name(base) for base in node.bases}
                if "BaseModel" in base_names:
                    relpath = path.relative_to(repo_root)
                    violations.append(f"{relpath}:{node.lineno}::{node.name}")
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and _base_name(node.value.func) == "Stack"
            ):
                relpath = path.relative_to(repo_root)
                violations.append(f"{relpath}:{node.lineno}")

    assert not violations, (
        "Examples must define endpoint/table classes as `class Name(Stack(BaseModel)):`.\n"
        + "\n".join(violations)
    )
