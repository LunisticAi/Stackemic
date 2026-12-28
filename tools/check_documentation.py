#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT_ROOTS = (
    ROOT / "docs",
    ROOT / ".docsdoc/templates",
    ROOT / ".agents/skills",
    ROOT / "packages",
)
ROOT_DOCUMENTS = tuple(
    ROOT / name for name in ("README.md", "ARCHITECTURE.md", "CONTRIBUTING.md", "SECURITY.md")
)
GENERATED_DOCUMENT_ROOTS = (
    ROOT / "docs/user",
    ROOT / "docs/developer",
    ROOT / ".agents/skills",
)
EXCLUDED_PARTS = {"archive", "build", "dist", "node_modules", "plans"}
EXCLUDED_DOCUMENT_MARKERS = ("-plan", "-prd", "claim-verification")
EXCLUDED_HISTORICAL_DOCUMENTS = frozenset(
    f"docs/{name}"
    for name in (
        "architecture/v6-execution-checklist.md",
        "architecture/v8-execution-checklist.md",
    )
)
HISTORICAL_STATUS = re.compile(r"^\s*(?:status|historical note):.*\bhistorical\b", re.IGNORECASE)
FENCE = re.compile(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
LINK = re.compile(r"!?(?:\[[^\]]*\])\((?P<target>[^)]+)\)")
HTML_LINK = re.compile(r"(?:href|src)=[\"'](?P<target>[^\"']+)[\"']")
REFERENCE_LINK = re.compile(r"^\s*\[[^\]]+\]:\s*(?P<target>\S+)")
REFERENCE_USE = re.compile(r"(?<!!)\[(?P<label>[^\]]+)\]\[(?P<reference>[^\]]*)\]")
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(?P<title>.+?)\s*#*\s*$")
EXPLICIT_ANCHOR = re.compile(r"<(?:a|span)\s+(?:id|name)=[\"'](?P<anchor>[^\"']+)[\"']")
INLINE_CODE = re.compile(r"(?<!`)`(?P<value>[^`\n]+)`(?!`)")
SKILL_OPEN = re.compile(r"<Skill\b(?P<attrs>[^>]*)>", re.IGNORECASE)
SKILL_NAME = re.compile(r"\bskill\s*=\s*[\"'](?P<value>[^\"']+)[\"']", re.IGNORECASE)
REPOSITORY_PATH_PREFIXES = (
    ".github/",
    ".docsdoc/",
    "deploy/",
    "docs/",
    "examples/",
    "packages/",
    "tools/",
)
REPOSITORY_PATH_NAMES = {
    ".dockerignore",
    ".gitignore",
    "AGENTS.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "Makefile",
    "README.md",
    "pyproject.toml",
    "uv.lock",
    "version.txt",
}


def documentation_files() -> list[Path]:
    paths = list(ROOT_DOCUMENTS)
    for root in DOCUMENT_ROOTS:
        for path in root.rglob("*"):
            if path.suffix.lower() not in {".md", ".mdx"}:
                continue
            relative = path.relative_to(root)
            if any(part in EXCLUDED_PARTS for part in relative.parts):
                continue
            if any(marker in path.stem for marker in EXCLUDED_DOCUMENT_MARKERS):
                continue
            if path.relative_to(ROOT).as_posix() in EXCLUDED_HISTORICAL_DOCUMENTS:
                continue
            paths.append(path)
    return sorted(set(paths))


def _resolved_link(source: Path, target: str) -> Path | None:
    split = urlsplit(target)
    if split.scheme or split.netloc or split.path.startswith("/"):
        return None
    if not split.path:
        return source if split.fragment else None
    if "{" in split.path or "}" in split.path:
        return None
    decoded = unquote(split.path)
    candidate = (source.parent / decoded).resolve()
    try:
        candidate.relative_to(ROOT)
    except ValueError:
        return Path()
    candidates = [candidate]
    if candidate.suffix == "":
        candidates.extend(
            (
                candidate.with_suffix(".md"),
                candidate.with_suffix(".mdx"),
                candidate / "index.md",
                candidate / "index.mdx",
            )
        )
    return next((path for path in candidates if path.exists()), Path())


def _rendered_link_source(path: Path, skill: str | None) -> Path:
    """Resolve template links from their emitted document or skill location."""
    if skill:
        return ROOT / ".agents/skills" / skill / "SKILL.md"
    template_root = ROOT / ".docsdoc/templates"
    try:
        relative = path.relative_to(template_root)
    except ValueError:
        return path
    if len(relative.parts) < 2 or relative.parts[0] not in {"user", "developer"}:
        return path
    return (ROOT / "docs" / relative).with_suffix(".md")


def _anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        heading = HEADING.match(line)
        if heading is not None:
            title = re.sub(r"<[^>]+>", "", heading.group("title"))
            slug = re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-")
            anchors.add(re.sub(r"-+", "-", slug))
        anchors.update(match.group("anchor") for match in EXPLICIT_ANCHOR.finditer(line))
    return anchors


def _repository_reference(value: str) -> tuple[str, str | None] | None:
    candidate = value.strip()
    if not candidate or any(character.isspace() for character in candidate):
        return None
    candidate = candidate.removeprefix("./")
    repository_path, separator, symbol = candidate.partition("::")
    repository_path = repository_path.split("#", 1)[0]
    repository_path = re.sub(r":L?\d+(?:-L?\d+)?$", "", repository_path)
    if not (
        repository_path in REPOSITORY_PATH_NAMES
        or repository_path.startswith(REPOSITORY_PATH_PREFIXES)
    ):
        return None
    return repository_path, symbol if separator else None


def _python_symbols(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    symbols: set[str] = set()

    def visit(nodes: list[ast.stmt], parents: tuple[str, ...] = ()) -> None:
        for node in nodes:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = (*parents, node.name)
                symbols.add(".".join(qualified))
                visit(node.body, qualified)

    visit(tree.body)
    return symbols


def _check_repository_reference(value: str) -> str | None:
    reference = _repository_reference(value)
    if reference is None:
        return None
    relative, symbol = reference
    matches = (
        sorted(ROOT.glob(relative)) if any(character in relative for character in "*?[") else []
    )
    if not matches:
        direct = (ROOT / relative).resolve()
        try:
            direct.relative_to(ROOT.resolve())
        except ValueError:
            return f"missing repository path: {relative}"
        if direct.exists():
            matches = [direct]
    if not matches:
        return f"missing repository path: {relative}"
    if symbol is None:
        return None
    if len(matches) != 1:
        return f"symbol requires one repository file: {value}"
    if matches[0].suffix != ".py":
        source = matches[0].read_text(encoding="utf-8")
        terminal = symbol.rsplit(".", 1)[-1]
        if re.search(rf"\b{re.escape(terminal)}\b", source) is None:
            return f"missing source symbol: {value}"
        return None
    try:
        symbols = _python_symbols(matches[0])
    except (OSError, SyntaxError) as exc:
        return f"cannot inspect Python symbol: {value}: {exc}"
    if symbol not in symbols:
        return f"missing Python symbol: {value}"
    return None


def _fence_options(info: str) -> dict[str, str]:
    options: dict[str, str] = {}
    for token in info.split()[1:]:
        key, separator, value = token.partition("=")
        if separator:
            options[key] = value
    return options


def _declared_stackemic_extras() -> set[str]:
    # User-facing extras belong to install distribution, not stackemic-core.
    metadata_path = ROOT / "packages/distributions/stackemic/pyproject.toml"
    if not metadata_path.exists():
        return set()
    import tomllib

    metadata: dict[str, Any] = tomllib.loads(metadata_path.read_text(encoding="utf-8"))
    return set(metadata["project"]["optional-dependencies"])


def _is_historical_document(lines: list[str]) -> bool:
    return any(HISTORICAL_STATUS.match(line) is not None for line in lines[:20])


def _check_python_fence(
    source: Path,
    line_number: int,
    code: str,
    options: dict[str, str],
) -> list[str]:
    mode = options.get("docs-check")
    if mode is None:
        return []
    resolved_source = source.resolve()
    if any(resolved_source.is_relative_to(root.resolve()) for root in GENERATED_DOCUMENT_ROOTS):
        return []
    relative = source.relative_to(ROOT)
    if mode not in {"imports", "execute"}:
        return [f"{relative}:{line_number}: unknown docs-check mode: {mode}"]
    requested_extras = {extra for extra in options.get("extras", "").split(",") if extra}
    undeclared = requested_extras - _declared_stackemic_extras()
    if undeclared:
        return [
            f"{relative}:{line_number}: undeclared Stackemic extras: {', '.join(sorted(undeclared))}"
        ]
    tree = ast.parse(code, filename=f"{relative}:{line_number}")
    if mode == "imports":
        import_nodes: list[ast.stmt] = [
            node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        code = ast.unparse(ast.Module(body=import_nodes, type_ignores=[]))
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode == 0:
        return []
    detail = (completed.stderr.strip() or completed.stdout.strip()).splitlines()[-1]
    return [f"{relative}:{line_number}: Python fence {mode} failed: {detail}"]


def check_quickstart() -> list[str]:
    command = [sys.executable, str(ROOT / "examples/quickstart.py")]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode == 0:
        return []
    detail = (completed.stderr.strip() or completed.stdout.strip()).splitlines()[-1]
    return [f"examples/quickstart.py: runtime smoke failed: {detail}"]


def check_document(path: Path) -> list[str]:
    failures: list[str] = []
    relative = path.relative_to(ROOT)
    lines = path.read_text(encoding="utf-8").splitlines()
    open_character: str | None = None
    open_length = 0
    open_line = 0
    open_language = ""
    open_info = ""
    code_lines: list[str] = []
    reference_definitions: set[str] = set()
    reference_uses: list[tuple[int, str]] = []
    historical = _is_historical_document(lines)
    active_skill: str | None = None

    for line_number, line in enumerate(lines, start=1):
        match = FENCE.match(line)
        if match is not None:
            fence = match.group("fence")
            info = match.group("info").strip()
            if open_character is None:
                open_character = fence[0]
                open_length = len(fence)
                open_language = info.split(maxsplit=1)[0].lower() if info else ""
                open_info = info
                open_line = line_number
                code_lines = []
                continue
            if fence[0] == open_character and len(fence) >= open_length and not info:
                if open_language in {"python", "py"}:
                    code = textwrap.dedent("\n".join(code_lines))
                    try:
                        compile(
                            code,
                            f"{relative}:{open_line}",
                            "exec",
                            flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
                        )
                    except SyntaxError as exc:
                        failures.append(f"{relative}:{open_line}: invalid Python fence: {exc.msg}")
                    else:
                        failures.extend(
                            _check_python_fence(
                                path,
                                open_line,
                                code,
                                _fence_options(open_info),
                            )
                        )
                open_character = None
                open_length = 0
                open_language = ""
                open_info = ""
                code_lines = []
                continue

        if open_character is not None:
            code_lines.append(line)
            continue

        skill_open = SKILL_OPEN.search(line)
        if skill_open is not None:
            skill_match = SKILL_NAME.search(skill_open.group("attrs"))
            active_skill = skill_match.group("value") if skill_match is not None else None

        if not historical:
            for inline in INLINE_CODE.finditer(line):
                value = inline.group("value")
                failure = _check_repository_reference(value)
                if failure is not None:
                    failures.append(f"{relative}:{line_number}: {failure}")

        link_line = re.sub(r"`[^`]*`", "", line)
        targets = [match.group("target") for match in LINK.finditer(link_line)]
        targets.extend(match.group("target") for match in HTML_LINK.finditer(link_line))
        reference = REFERENCE_LINK.match(link_line)
        if reference is not None:
            target = reference.group("target")
            targets.append(target)
            reference_definitions.add(link_line.split("]", 1)[0].lstrip()[1:].strip().lower())
        for usage in REFERENCE_USE.finditer(link_line):
            identifier = (usage.group("reference") or usage.group("label")).strip().lower()
            reference_uses.append((line_number, identifier))
        for raw_target in targets:
            target = raw_target.strip().split(maxsplit=1)[0].strip("<>")
            resolved = _resolved_link(_rendered_link_source(path, active_skill), target)
            if resolved == Path():
                failures.append(f"{relative}:{line_number}: missing link target: {target}")
                continue
            fragment = unquote(urlsplit(target).fragment)
            if (
                resolved is not None
                and fragment
                and not re.fullmatch(r"L\d+(?:-L\d+)?", fragment)
                and fragment not in _anchors(resolved)
            ):
                failures.append(f"{relative}:{line_number}: missing link anchor: #{fragment}")

        if re.search(r"</Skill>\s*$", line, re.IGNORECASE):
            active_skill = None

    if open_character is not None:
        failures.append(f"{relative}:{open_line}: unbalanced Markdown code fence")
    for line_number, identifier in reference_uses:
        if identifier not in reference_definitions:
            failures.append(
                f"{relative}:{line_number}: missing reference-link definition: [{identifier}]"
            )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--path", action="append", default=[])
    parser.add_argument("--quickstart", action="store_true")
    args = parser.parse_args()
    failures: list[str] = []
    if args.path:
        files: list[Path] = []
        for raw_path in args.path:
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = ROOT / candidate
            candidate = candidate.resolve()
            try:
                candidate.relative_to(ROOT.resolve())
            except ValueError:
                failures.append(f"documentation path is outside repository root: {raw_path}")
                continue
            if not candidate.is_file():
                failures.append(f"documentation path does not exist: {raw_path}")
                continue
            files.append(candidate)
        files = sorted(set(files))
        failures.extend(failure for path in files for failure in check_document(path))
        if args.quickstart:
            failures.extend(check_quickstart())
    else:
        files = documentation_files()
        failures.extend(failure for path in files for failure in check_document(path))
        failures.extend(check_quickstart())
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    smoke = " and quickstart runtime smoke" if not args.path or args.quickstart else ""
    print(f"Documentation validation passed for {len(files)} files{smoke}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
