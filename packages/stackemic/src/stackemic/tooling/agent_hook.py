"""Agent lifecycle hooks for Stackemic project diagnostics."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence, cast

from stackemic.tooling.analysis import AnalyzerConfig, RepositoryAnalyzer
from stackemic.tooling.analysis.applications import common_worktree_root
from stackemic.tooling.analysis.config import DEFAULT_METADATA_TIMEOUT_MS
from stackemic.tooling.analysis.types import StackemicDiagnostic

MUTATION_TOOL_NAMES = frozenset(
    {
        "apply_patch",
        "write",
        "edit",
        "multiedit",
        "multi_edit",
        "patch",
    }
)

DiagnosticsRunner = Callable[[tuple[Path, ...], Path], Sequence[StackemicDiagnostic]]


def main(argv: Sequence[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if args not in (["codex-post-tool-use"], ["opencode-post-tool-use"]):
        print(
            "Usage: python -m stackemic.tooling.agent_hook "
            "{codex-post-tool-use|opencode-post-tool-use}",
            file=sys.stderr,
        )
        return 2

    raw_input = sys.stdin.read()
    if not raw_input.strip():
        return 0

    try:
        payload = json.loads(raw_input)
    except json.JSONDecodeError as exc:
        print(f"Stackemic agent hook received invalid JSON: {exc}", file=sys.stderr)
        return 1

    output = (
        run_codex_post_tool_use_hook(payload, cwd=Path.cwd())
        if args == ["codex-post-tool-use"]
        else run_opencode_post_tool_use_hook(payload, cwd=Path.cwd())
    )
    if output:
        print(output)
    return 0


def run_codex_post_tool_use_hook(
    payload: object,
    *,
    cwd: Path,
    run_diagnostics: DiagnosticsRunner | None = None,
) -> str:
    reason = run_mutation_hook(payload, cwd=cwd, run_diagnostics=run_diagnostics)
    if not reason:
        return ""
    return json.dumps(
        {
            "decision": "block",
            "reason": reason,
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": reason,
            },
        },
        sort_keys=True,
    )


def run_opencode_post_tool_use_hook(
    payload: object,
    *,
    cwd: Path,
    run_diagnostics: DiagnosticsRunner | None = None,
) -> str:
    reason = run_mutation_hook(payload, cwd=cwd, run_diagnostics=run_diagnostics)
    return json.dumps({"diagnostics": reason}, sort_keys=True)


def run_mutation_hook(
    payload: object,
    *,
    cwd: Path,
    run_diagnostics: DiagnosticsRunner | None = None,
) -> str:
    file_paths = extract_mutated_python_files(payload, cwd=cwd)
    if not file_paths:
        return ""

    analysis_root = common_worktree_root(file_paths, fallback=cwd)
    diagnostics_runner = run_diagnostics if callable(run_diagnostics) else analyze_files
    diagnostics = _unique_diagnostics(diagnostics_runner(file_paths, analysis_root))
    if not diagnostics:
        return ""

    return format_diagnostic_block(file_paths, analysis_root, diagnostics)


def analyze_files(
    paths: tuple[Path, ...],
    cwd: Path,
) -> tuple[StackemicDiagnostic, ...]:
    analyzer = RepositoryAnalyzer(_analyzer_config(cwd))
    return cast(tuple[StackemicDiagnostic, ...], analyzer.analyze_files(paths).diagnostics)


def _analyzer_config(cwd: Path) -> AnalyzerConfig:
    timeout_raw = os.environ.get("STACKEMIC_METADATA_TIMEOUT_MS", "").strip()
    try:
        timeout_ms = int(timeout_raw) if timeout_raw else DEFAULT_METADATA_TIMEOUT_MS
    except ValueError:
        timeout_ms = DEFAULT_METADATA_TIMEOUT_MS

    artifacts_raw = os.environ.get("STACKEMIC_METADATA_ARTIFACTS_PATH", "").strip()
    return AnalyzerConfig(
        project_root=cwd,
        metadata_module=_optional_env("STACKEMIC_METADATA_MODULE"),
        metadata_symbol=os.environ.get("STACKEMIC_METADATA_SYMBOL", "app"),
        metadata_import_paths=_import_paths_env("STACKEMIC_METADATA_IMPORT_PATHS"),
        metadata_timeout_ms=timeout_ms,
        metadata_artifacts_path=Path(artifacts_raw).expanduser() if artifacts_raw else None,
        metadata_python=_optional_env("STACKEMIC_METADATA_PYTHON"),
    )


def _optional_env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def _import_paths_env(name: str) -> tuple[str, ...]:
    value = os.environ.get(name, "")
    return tuple(path.strip() for path in value.split(os.pathsep) if path.strip())


def extract_mutated_python_files(payload: object, *, cwd: Path) -> tuple[Path, ...]:
    if not isinstance(payload, Mapping):
        return ()
    if not _is_mutation_tool(payload.get("tool_name")):
        return ()
    if _is_failed_tool_response(payload.get("tool_response")):
        return ()

    tool_input = payload.get("tool_input")
    input_mapping = tool_input if isinstance(tool_input, Mapping) else {}
    raw_paths: set[str] = set()
    _add_patch_payload(raw_paths, tool_input)
    _add_string(raw_paths, input_mapping.get("path"))
    _add_string(raw_paths, input_mapping.get("file"))
    _add_string(raw_paths, input_mapping.get("filename"))
    _add_string(raw_paths, input_mapping.get("filePath"))
    _add_string(raw_paths, input_mapping.get("file_path"))
    _add_string_array(raw_paths, input_mapping.get("paths"))
    _add_string_array(raw_paths, input_mapping.get("filePaths"))
    _add_string_array(raw_paths, input_mapping.get("file_paths"))
    _add_patch_payload(raw_paths, input_mapping.get("input"))
    _add_patch_payload(raw_paths, input_mapping.get("patch"))
    _add_patch_payload(raw_paths, input_mapping.get("patchText"))
    _add_patch_payload(raw_paths, input_mapping.get("patch_text"))
    _add_patch_payload(raw_paths, input_mapping.get("command"))
    _add_patch_files(raw_paths, input_mapping.get("files"))
    _add_patch_files(raw_paths, input_mapping.get("changes"))

    paths: list[Path] = []
    seen: set[Path] = set()
    for raw_path in sorted(raw_paths):
        candidate = Path(raw_path).expanduser()
        path = candidate if candidate.is_absolute() else cwd / candidate
        path = path.resolve()
        if path in seen or path.suffix != ".py":
            continue
        seen.add(path)
        paths.append(path)
    return tuple(paths)


def _is_mutation_tool(value: object) -> bool:
    return isinstance(value, str) and value.lower() in MUTATION_TOOL_NAMES


def _is_failed_tool_response(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    return (
        value.get("isError") is True
        or value.get("is_error") is True
        or value.get("error") is True
        or value.get("status") == "error"
    )


def _add_string(paths: set[str], value: object) -> None:
    if isinstance(value, str) and value.strip():
        paths.add(value.strip())


def _add_string_array(paths: set[str], value: object) -> None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return
    for item in value:
        _add_string(paths, item)


def _add_patch_payload(paths: set[str], value: object) -> None:
    if not isinstance(value, str):
        return
    for line in value.splitlines():
        path = _extract_patch_header_path(line)
        if path is not None:
            paths.add(path)


def _extract_patch_header_path(line: str) -> str | None:
    for prefix in (
        "*** Add File: ",
        "*** Update File: ",
        "*** Delete File: ",
        "*** Move to: ",
    ):
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return None


def _add_patch_files(paths: set[str], value: object) -> None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return
    for item in value:
        if not isinstance(item, Mapping):
            continue
        _add_string(paths, item.get("path"))
        _add_string(paths, item.get("filePath"))
        _add_string(paths, item.get("file_path"))
        _add_string(paths, item.get("movePath"))
        _add_string(paths, item.get("move_path"))


def format_diagnostic_block(
    paths: Sequence[Path],
    cwd: Path,
    diagnostics: Iterable[StackemicDiagnostic],
) -> str:
    rel_paths = ", ".join(_display_path(path, cwd) for path in paths)
    lines = [f"Stackemic diagnostics after editing {rel_paths}:"]
    for diagnostic in diagnostics:
        location = _diagnostic_location(diagnostic, cwd, fallback=paths[0])
        lines.append(
            f"- {diagnostic.severity.upper()} {diagnostic.code} {location}: {diagnostic.message}"
        )
    return "\n".join(lines)


def _unique_diagnostics(
    diagnostics: Iterable[StackemicDiagnostic],
) -> tuple[StackemicDiagnostic, ...]:
    unique: list[StackemicDiagnostic] = []
    seen: set[tuple[object, ...]] = set()
    for diagnostic in diagnostics:
        key = (
            diagnostic.code,
            diagnostic.message,
            diagnostic.severity,
            diagnostic.range.path,
            diagnostic.range.start_line,
            diagnostic.range.start_col,
            diagnostic.range.end_line,
            diagnostic.range.end_col,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(diagnostic)
    return tuple(unique)


def _diagnostic_location(diagnostic: StackemicDiagnostic, cwd: Path, *, fallback: Path) -> str:
    diagnostic_path = diagnostic.range.path
    path = fallback if str(diagnostic_path) == "." else diagnostic_path
    if not path.is_absolute():
        path = cwd / path
    return (
        f"{_display_path(path, cwd)}:{diagnostic.range.start_line}:{diagnostic.range.start_col + 1}"
    )


def _display_path(path: Path, cwd: Path) -> str:
    try:
        return path.resolve().relative_to(cwd.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


if __name__ == "__main__":
    raise SystemExit(main())
