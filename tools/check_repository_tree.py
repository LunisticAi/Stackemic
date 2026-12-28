"""Refuse files that do not belong to the product, such as plans and worklogs.

Without an option, the check reads each tracked file. With ``--staged``, it reads only the files
that the next commit adds. It uses the standard library only and also runs from standard input.
"""

from __future__ import annotations

import re
import subprocess
import sys

ALLOWED_ROOT = frozenset(
    {
        ".agents",
        ".docsdoc",
        ".github",
        ".jungl",
        "deploy",
        "docs",
        "examples",
        "packages",
        "tools",
        ".dockerignore",
        ".docsdoc.json",
        ".gitattributes",
        ".gitignore",
        ".gitleaks.toml",
        ".gitleaksignore",
        ".jungl.json",
        ".node-version",
        ".nvmrc",
        ".pre-commit-config.yaml",
        ".python-version",
        "AGENTS.md",
        "ARCHITECTURE.md",
        "CHANGELOG.md",
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "CONTRIBUTORS.md",
        "LICENSE",
        "Makefile",
        "README.md",
        "SECURITY.md",
        "conftest.py",
        "mypy-operations.ini",
        "pyproject.toml",
        "uv.lock",
        "version.txt",
    }
)
ALLOWED_DOCS = frozenset({"README.md", "changelog", "developer", "user"})
WORK_FOLDERS = frozenset(
    {
        ".claude",
        ".codetheplan",
        ".opencode",
        ".stackemic-cache",
        ".worklogs",
        "plans",
        "superpowers",
        "thoughts",
        "worklogs",
    }
)
WORK_DOCUMENT = re.compile(r"(?:^|[-_.])worklogs?(?:[-_.].*)?\.(?:md|mdx|txt)$", re.IGNORECASE)
CHANGE_RECORDS = ".docsdoc/changes/"
"""Docsdoc names these files after the change, so a title can hold any word."""

HELP = (
    "Keep plans, worklogs, notes, caches, and tool output outside the repository.\n"
    "If a file is part of the product, add its name to tools/check_repository_tree.py."
)


def find_problems(paths: list[str]) -> list[str]:
    """Return one line for each path that does not belong to the product."""
    problems = []
    for path in paths:
        if path.startswith(CHANGE_RECORDS):
            continue
        parts = path.split("/")
        work_folder = next((part for part in parts[:-1] if part in WORK_FOLDERS), None)
        if work_folder is not None:
            problems.append(f"{path}: the folder {work_folder} holds work files")
        elif parts[-1] == "CLAUDE.md":
            problems.append(f"{path}: agent guidance belongs in AGENTS.md")
        elif WORK_DOCUMENT.search(parts[-1]):
            problems.append(f"{path}: this is a worklog")
        elif parts[0] not in ALLOWED_ROOT:
            problems.append(f"{path}: {parts[0]} is not in the list of root names")
        elif parts[0] == "docs" and parts[1] not in ALLOWED_DOCS:
            problems.append(f"{path}: docs/{parts[1]} is not in the list of documentation folders")
    return problems


def _paths(*, staged: bool) -> list[str]:
    command = (
        ["git", "diff", "--cached", "--no-renames", "--diff-filter=A", "--name-only", "-z"]
        if staged
        else ["git", "ls-files", "--full-name", "-z"]
    )
    output = subprocess.run(command, check=True, capture_output=True).stdout
    return [path for path in output.decode("utf-8", "surrogateescape").split("\0") if path]


def main(arguments: list[str]) -> int:
    if arguments not in ([], ["--staged"]):
        print("Usage: check_repository_tree.py [--staged]", file=sys.stderr)
        return 2
    problems = find_problems(_paths(staged=bool(arguments)))
    if not problems:
        return 0
    print("These files do not belong in the repository:", file=sys.stderr)
    for problem in problems:
        print(f"  {problem.encode('utf-8', 'backslashreplace').decode()}", file=sys.stderr)
    print(HELP, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
