#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
GENERATION_SECTIONS = ("code", "docs", "skills")
MATERIAL_ACTIONS = {"create", "update", "remove"}


def _docsdoc_python() -> Path:
    interpreter = ROOT / ".venv-docsdoc/bin/python"
    if not interpreter.is_file() or not interpreter.stat().st_mode & 0o111:
        raise RuntimeError(
            "Repository-local Docsdoc interpreter is missing: "
            f"{interpreter}. Run `make docsdoc-bootstrap`."
        )
    return interpreter


def _require_reference_support() -> None:
    """Fail before Docsdoc runs unless pinned native references are available."""

    interpreter = _docsdoc_python()
    probe = (
        "from docsdoc.contracts.references import ReferenceGraph\n"
        "from docsdoc.shared.reference_graph import select_reference_closure\n"
        "from docsdoc.extensions.skill_adapters.registry import get_skill_adapter\n"
        "adapter = get_skill_adapter('codex')\n"
        "assert adapter is not None and adapter.subdir == ('.agents', 'skills')\n"
        "assert ReferenceGraph is not None and select_reference_closure is not None\n"
    )
    completed = subprocess.run(
        [str(interpreter), "-c", probe],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr.strip() or completed.stdout.strip()).splitlines()
        suffix = f" ({detail[-1]})" if detail else ""
        raise RuntimeError(
            f"Pinned Docsdoc lacks native reference support; run `make docsdoc-bootstrap`{suffix}."
        )


def _run(*arguments: str) -> dict[str, Any]:
    _require_reference_support()
    interpreter = _docsdoc_python()
    completed = subprocess.run(
        [str(interpreter), str(ROOT / "tools/run_docsdoc_local.py"), *arguments],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or completed.stdout.strip())
    result = cast(dict[str, Any], json.loads(completed.stdout))
    if result.get("ok") is False:
        raise RuntimeError(
            f"Docsdoc {arguments[0] if arguments else 'command'} returned ok:false: "
            f"{json.dumps(result, sort_keys=True)}"
        )
    return result


def _material_changes(plan: dict[str, Any]) -> list[str]:
    changes: list[str] = []
    for section in GENERATION_SECTIONS:
        section_data = plan.get(section) or {}
        for change in section_data.get("changes") or ():
            action = str(change.get("action") or "")
            relative = str(change.get("rel_path") or "")
            if action == "unchanged":
                continue
            if action not in MATERIAL_ACTIONS:
                raise RuntimeError(
                    f"Docsdoc returned unsupported dispatch action {action!r} for {relative!r}."
                )
            changes.append(f"{action}: {relative}")
    return changes


def _directory_issues(directories: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every documentation folder that no route or template explains."""
    if directories.get("status") == "ok":
        return []
    findings = directories.get("findings") or directories.get("issues") or []
    if not findings:
        raise RuntimeError("Docsdoc returned a directory failure without findings.")
    return list(findings)


def _dispatch(*, dry_run: bool) -> dict[str, Any]:
    return _run(
        "dispatch",
        "--target",
        "all",
        "--strict",
        "--dry-run" if dry_run else "--no-dry-run",
        "--project-root",
        str(ROOT),
        "--output",
        "json",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    try:
        if args.probe:
            _require_reference_support()
            print("Pinned Docsdoc reference support is available.")
            return 0
        _run(
            "doctor",
            "--strict",
            "--project-root",
            str(ROOT),
            "--output",
            "json",
        )
        status = _run(
            "status",
            "--project-root",
            str(ROOT),
            "--full-details",
            "--output",
            "json",
        )
        directories = status.get("directories") or {}
        issues = _directory_issues(directories)
        if issues:
            raise RuntimeError(json.dumps(issues, indent=2))
        changes = _material_changes(_dispatch(dry_run=True))
    except (RuntimeError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.apply and changes:
        try:
            _dispatch(dry_run=False)
            remaining = _material_changes(_dispatch(dry_run=True))
        except (RuntimeError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if remaining:
            print("Docsdoc outputs remain stale after dispatch:", file=sys.stderr)
            print("\n".join(remaining), file=sys.stderr)
            return 1
        print("Docsdoc generated outputs were refreshed.")
        return 0
    if changes:
        print("Docsdoc generated outputs are stale:", file=sys.stderr)
        print("\n".join(changes), file=sys.stderr)
        return 1
    print("Docsdoc templates and generated outputs are synchronized.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
