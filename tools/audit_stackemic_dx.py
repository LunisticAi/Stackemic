#!/usr/bin/env python3
"""Audit Stackemic DX guardrails across examples, docs, and TS surfaces."""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Sequence

HTTP_DECORATORS = {"GET", "POST", "PATCH", "PUT", "DELETE"}
ROOT_VERB_METHODS = {"get", "post", "put", "patch", "delete"}

SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


@dataclass
class Finding:
    severity: str
    rule: str
    path: Path
    line: int
    message: str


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


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _scan_regex(
    text: str,
    path: Path,
    patterns: Sequence[tuple[re.Pattern[str], str, str, str]],
) -> List[Finding]:
    findings: List[Finding] = []
    lines = text.splitlines()
    for idx, line in enumerate(lines, 1):
        for regex, severity, rule, message in patterns:
            if regex.search(line):
                findings.append(Finding(severity, rule, path, idx, message))
    return findings


def _example_python_findings(path: Path) -> List[Finding]:
    text = _read_text(path)
    findings: List[Finding] = []

    banned_patterns = [
        (
            re.compile(r"\bcreate_engine\s*\("),
            "P1",
            "no-manual-engine",
            "Use Stackemic database objects (SQLite/DatabaseUrl) instead of create_engine in examples.",
        ),
        (
            re.compile(r"\b(?:sqlite_session_factory|sqlalchemy_session_factory)\s*\("),
            "P1",
            "no-legacy-database-factory",
            "Use database=SQLite(...) or database=DatabaseUrl(...) instead of legacy session factories.",
        ),
        (
            re.compile(r"\bsession_factory\s*="),
            "P1",
            "no-stackemic-session-factory",
            "Use Stackemic(..., database=SQLite(...)) instead of session_factory= app wiring.",
        ),
        (
            re.compile(r"\bsessionmaker\s*\("),
            "P1",
            "no-manual-sessionmaker",
            "Remove sessionmaker wiring from examples.",
        ),
        (
            re.compile(r"Session\.use\s*\("),
            "P1",
            "no-script-session-use",
            "Do not show script-level Session.use(...) in examples.",
        ),
        (
            re.compile(r"\bsession_local\s*\("),
            "P1",
            "no-session-local-plumbing",
            "Do not show session_local plumbing in examples.",
        ),
        (
            re.compile(r"metadata\.create_all\s*\("),
            "P1",
            "no-manual-create-all",
            "Do not show manual metadata.create_all(...) in DX examples.",
        ),
        (
            re.compile(r"get_db\.engine"),
            "P1",
            "no-get-db-engine",
            "Do not use get_db.engine in DX examples.",
        ),
        (
            re.compile(r"\bTestClient\b"),
            "P1",
            "no-runtime-testclient",
            "Do not use TestClient for backend runtime flow examples.",
        ),
        (
            re.compile(r"\bnext\s*\(\s*session_binding\s*\)"),
            "P1",
            "no-generator-driving",
            "Do not manually drive session dependency generators in examples.",
        ),
        (
            re.compile(r"session_binding\.close\s*\("),
            "P1",
            "no-generator-driving",
            "Do not manually close dependency generator handles in examples.",
        ),
        (
            re.compile(r"def\s+_?session_scope\s*\("),
            "P2",
            "no-custom-session-scope",
            "Avoid custom session scope wrappers in DX examples.",
        ),
    ]
    findings.extend(_scan_regex(text, path, banned_patterns))

    tree = ast.parse(text, filename=str(path))

    session_imported = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "stackemic":
            if any(alias.name == "Session" for alias in node.names):
                session_imported = True
                break

    has_endpoint = False

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue

        base_names = {_base_name(base) for base in node.bases}
        is_constellation_class = "Constellation" in base_names

        for method in node.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            decorator_names = {_decorator_name(dec) for dec in method.decorator_list}
            is_decorated_endpoint = bool(decorator_names.intersection(HTTP_DECORATORS))
            is_root_verb_endpoint = method.name in ROOT_VERB_METHODS
            is_constellation_public = is_constellation_class and not method.name.startswith("_")

            if not (is_decorated_endpoint or is_root_verb_endpoint or is_constellation_public):
                continue

            has_endpoint = True

            args = method.args.args
            if not args or args[0].arg != "self":
                findings.append(
                    Finding(
                        "P1",
                        "self-first",
                        path,
                        method.lineno,
                        f"{node.name}.{method.name} must declare `self` first.",
                    )
                )

    if has_endpoint and not session_imported:
        findings.append(
            Finding(
                "P2",
                "session-import",
                path,
                1,
                "Example defines endpoints but does not import Session from stackemic.",
            )
        )

    return findings


def _docs_findings(repo: Path) -> List[Finding]:
    findings: List[Finding] = []

    doc_targets = [
        repo / "examples/README.md",
        repo / "docs/user/09-operate/01-testing.md",
        repo / "docs/user/09-operate/06-bootstrap.md",
        repo / "docs/user/09-operate/02-security.md",
        repo / "docs/user/06-capabilities/11-client-artifacts.md",
        repo / "packages/apps/devtools/README.md",
    ]

    common_banned = [
        (
            re.compile(r"with\s+Session\.use\s*\("),
            "P2",
            "docs-no-session-use",
            "Do not teach script-level Session.use(...) in DX-facing docs.",
        ),
        (
            re.compile(r"get_db\.session_local\s*\("),
            "P2",
            "docs-no-session-local",
            "Do not expose get_db.session_local() in DX-facing docs.",
        ),
        (
            re.compile(r"get_db\.engine"),
            "P2",
            "docs-no-get-db-engine",
            "Do not expose get_db.engine in DX-facing docs.",
        ),
        (
            re.compile(r"\bcreate_engine\s*\("),
            "P2",
            "docs-no-create-engine",
            "Avoid manual create_engine wiring in DX-facing docs.",
        ),
        (
            re.compile(r"\b(?:sqlite_session_factory|sqlalchemy_session_factory)\s*\("),
            "P2",
            "docs-no-legacy-database-factory",
            "Teach database=SQLite(...) or database=DatabaseUrl(...), not legacy session factories.",
        ),
        (
            re.compile(r"\bsession_factory\s*="),
            "P2",
            "docs-no-stackemic-session-factory",
            "Teach Stackemic(..., database=SQLite(...)), not session_factory= app wiring.",
        ),
        (
            re.compile(r"\bsessionmaker\s*\("),
            "P2",
            "docs-no-sessionmaker",
            "Avoid manual sessionmaker wiring in DX-facing docs.",
        ),
        (
            re.compile(r"\.\__table__\.metadata\.create_all"),
            "P2",
            "docs-no-create-all",
            "Do not show __table__.metadata.create_all(...) in DX-facing docs.",
        ),
    ]

    for path in doc_targets:
        if not path.exists():
            continue
        text = _read_text(path)
        findings.extend(_scan_regex(text, path, common_banned))

    # Keep README synchronized with current example inventory.
    examples_readme = repo / "examples/README.md"
    if examples_readme.exists():
        lines = _read_text(examples_readme).splitlines()
        for idx, line in enumerate(lines, 1):
            if "starlette_app/" in line:
                findings.append(
                    Finding(
                        "P2",
                        "stale-example-reference",
                        examples_readme,
                        idx,
                        "Remove stale reference to deleted legacy example paths.",
                    )
                )

    return findings


def _typescript_dx_findings(repo: Path) -> List[Finding]:
    findings: List[Finding] = []

    targets = [
        repo / "docs/user/06-capabilities/11-client-artifacts.md",
        repo / "packages/apps/devtools/README.md",
        repo / "examples/minimal_app/frontend/src/main.ts",
    ]

    # High-level stack method call with body wrapper is a DX anti-pattern.
    stack_body_wrapper = re.compile(r"\b[A-Za-z_]\w*Stack\.[A-Za-z_]\w*\s*\(\s*\{\s*body\s*:")

    # Runtime placeholder token anti-pattern in examples/snippets.
    pseudo_runtime_payload = re.compile(
        r"\bawait\b[^\n]*\(\s*\{[^\n}]*:\s*(?:number|string|boolean|int|float)\b"
    )

    for path in targets:
        if not path.exists():
            continue

        lines = _read_text(path).splitlines()
        for idx, line in enumerate(lines, 1):
            if stack_body_wrapper.search(line):
                findings.append(
                    Finding(
                        "P1",
                        "ts-no-body-wrapper",
                        path,
                        idx,
                        "Prefer stack method payload directly; avoid `{ body: ... }` wrapper on stack-method calls.",
                    )
                )

            if pseudo_runtime_payload.search(line):
                findings.append(
                    Finding(
                        "P1",
                        "ts-no-pseudo-runtime-types",
                        path,
                        idx,
                        "Do not use pseudo-runtime type tokens inside payload objects.",
                    )
                )

    return findings


def _collect_example_files(repo: Path) -> Iterable[Path]:
    examples_dir = repo / "examples"
    if not examples_dir.exists():
        return []
    return sorted(p for p in examples_dir.rglob("*.py") if p.is_file())


def _format_relative(path: Path, repo: Path) -> str:
    try:
        return str(path.relative_to(repo))
    except ValueError:
        return str(path)


def run(repo: Path) -> List[Finding]:
    findings: List[Finding] = []

    for path in _collect_example_files(repo):
        findings.extend(_example_python_findings(path))

    findings.extend(_docs_findings(repo))
    findings.extend(_typescript_dx_findings(repo))

    findings.sort(
        key=lambda f: (
            SEVERITY_ORDER.get(f.severity, 99),
            str(f.path),
            f.line,
            f.rule,
        )
    )
    return findings


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Audit Stackemic DX guardrails.")
    parser.add_argument("--repo", default=".", help="Repository root (default: cwd)")
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    findings = run(repo)

    if not findings:
        print("[OK] No DX guardrail violations found.")
        return 0

    print(f"[FAIL] Found {len(findings)} DX guardrail violation(s):")
    for item in findings:
        rel = _format_relative(item.path, repo)
        print(f"- [{item.severity}] {rel}:{item.line} {item.rule} :: {item.message}")

    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
