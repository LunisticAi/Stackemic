from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ComplexityBudget:
    target: str
    max_complexity: int
    max_lines: int


def load_complexity_budgets(path: Path) -> tuple[ComplexityBudget, ...]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return tuple(
        ComplexityBudget(
            target=target,
            max_complexity=int(values["max_complexity"]),
            max_lines=int(values["max_lines"]),
        )
        for target, values in sorted(payload.items())
    )


def _qualified_functions(tree: ast.AST) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.scope: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            qualified = ".".join([*self.scope, node.name])
            functions[qualified] = node
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._visit_function(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._visit_function(node)

    Visitor().visit(tree)
    return functions


def _cyclomatic_complexity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    branch_nodes = (
        ast.AsyncFor,
        ast.ExceptHandler,
        ast.For,
        ast.If,
        ast.IfExp,
        ast.Match,
        ast.Try,
        ast.While,
        ast.comprehension,
    )
    complexity = 1
    for child in ast.walk(node):
        if child is not node and isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            continue
        if isinstance(child, branch_nodes):
            complexity += 1
        elif isinstance(child, ast.BoolOp):
            complexity += max(1, len(child.values) - 1)
    return complexity


def check_complexity_budgets(
    root: Path,
    budgets: tuple[ComplexityBudget, ...],
) -> list[str]:
    violations: list[str] = []
    parsed_files: dict[Path, dict[str, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for budget in budgets:
        relative_path, qualified_name = budget.target.split("::", 1)
        path = root / relative_path
        functions = parsed_files.setdefault(
            path,
            _qualified_functions(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))),
        )
        node = functions.get(qualified_name)
        if node is None:
            violations.append(f"{budget.target}: target not found")
            continue
        line_count = int(getattr(node, "end_lineno", node.lineno)) - node.lineno + 1
        complexity = _cyclomatic_complexity(node)
        if line_count > budget.max_lines:
            violations.append(f"{budget.target}: {line_count} lines exceeds {budget.max_lines}")
        if complexity > budget.max_complexity:
            violations.append(
                f"{budget.target}: complexity {complexity} exceeds {budget.max_complexity}"
            )
    return violations


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    violations = check_complexity_budgets(
        root,
        load_complexity_budgets(root / "tools/complexity-budgets.json"),
    )
    if violations:
        print("\n".join(violations))
        return 1
    print("Reviewed complexity budgets passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
