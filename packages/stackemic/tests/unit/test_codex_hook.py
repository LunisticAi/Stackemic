from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from stackemic.tooling.agent_hook import (
    _analyzer_config,
    extract_mutated_python_files,
    format_diagnostic_block,
    run_codex_post_tool_use_hook,
    run_opencode_post_tool_use_hook,
)
from stackemic.tooling.analysis.types import SourceRange, StackemicDiagnostic


def _diagnostic(path: Path) -> StackemicDiagnostic:
    return StackemicDiagnostic(
        code="STACKEMIC_ENDPOINT_SELF_REQUIRED",
        message="Endpoint methods must declare self as the first parameter.",
        severity="error",
        range=SourceRange(path=path, start_line=3, start_col=4, end_line=3, end_col=8),
    )


def test_extract_mutated_python_files_from_apply_patch_payload(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text("from stackemic import BaseModel\n", encoding="utf-8")
    ignored = tmp_path / "README.md"
    ignored.write_text("# docs\n", encoding="utf-8")

    payload = {
        "tool_name": "apply_patch",
        "tool_input": {
            "command": "\n".join(
                [
                    "*** Begin Patch",
                    f"*** Update File: {edited.name}",
                    "+changed",
                    f"*** Update File: {ignored.name}",
                    "+changed",
                    "*** End Patch",
                ]
            )
        },
        "tool_response": {"status": "ok"},
    }

    assert extract_mutated_python_files(payload, cwd=tmp_path) == (edited.resolve(),)


def test_extract_mutated_python_files_from_codex_freeform_apply_patch_payload(
    tmp_path: Path,
) -> None:
    edited = tmp_path / "app.py"
    edited.write_text("from local_models import User\n", encoding="utf-8")

    payload = {
        "tool_name": "apply_patch",
        "tool_input": "\n".join(
            [
                "*** Begin Patch",
                f"*** Update File: {edited.name}",
                "+changed",
                "*** End Patch",
            ]
        ),
        "tool_response": {"status": "ok"},
    }

    assert extract_mutated_python_files(payload, cwd=tmp_path) == (edited.resolve(),)


def test_extract_mutated_python_files_ignores_failed_tools_and_deletes(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text("from stackemic import BaseModel\n", encoding="utf-8")

    failed_payload = {
        "tool_name": "Edit",
        "tool_input": {"path": str(edited)},
        "tool_response": {"isError": True},
    }
    delete_payload = {
        "tool_name": "apply_patch",
        "tool_input": {"command": f"*** Delete File: {edited.name}\n"},
        "tool_response": {"status": "ok"},
    }

    assert extract_mutated_python_files(failed_payload, cwd=tmp_path) == ()
    assert extract_mutated_python_files(delete_payload, cwd=tmp_path) == (edited.resolve(),)


def test_run_codex_post_tool_use_hook_returns_codex_block_with_diagnostics(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text(
        "from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "write",
            "tool_input": {"path": "app.py"},
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
        run_diagnostics=lambda paths, cwd: (_diagnostic(paths[0]),),
    )

    payload = json.loads(output)
    assert payload["decision"] == "block"
    assert payload["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in payload["reason"]
    assert "app.py:3:5" in payload["hookSpecificOutput"]["additionalContext"]


def test_run_codex_post_tool_use_hook_is_silent_when_clean(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text(
        "from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )

    output = run_codex_post_tool_use_hook(
        {"tool_name": "write", "tool_input": {"path": "app.py"}, "tool_response": {"status": "ok"}},
        cwd=tmp_path,
        run_diagnostics=lambda paths, cwd: (),
    )

    assert output == ""


def test_codex_hook_falls_back_when_diagnostics_runner_is_not_callable(
    tmp_path: Path,
) -> None:
    edited = tmp_path / "app.py"
    edited.write_text(
        "from stackemic import GET, Model\n\n"
        "class User(Model):\n"
        "    @GET('/users')\n"
        "    def list(name):\n"
        "        return name\n",
        encoding="utf-8",
    )

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "write",
            "tool_input": {"path": "app.py"},
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
        run_diagnostics="invalid",  # type: ignore[arg-type]
    )

    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in json.loads(output)["reason"]


def test_opencode_hook_response_has_stable_json_contract(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text("from local_models import User\n", encoding="utf-8")

    output = run_opencode_post_tool_use_hook(
        {
            "tool_name": "edit",
            "tool_input": {"filePath": "app.py"},
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
        run_diagnostics=lambda paths, cwd: (_diagnostic(paths[0]),),
    )

    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in json.loads(output)["diagnostics"]


def test_agent_hook_cli_runs_real_opencode_analysis(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text(
        "from stackemic import GET, Model\n\n"
        "class User(Model):\n"
        "    @GET('/users')\n"
        "    def list(name):\n"
        "        return name\n",
        encoding="utf-8",
    )
    payload = {
        "tool_name": "apply_patch",
        "tool_input": f"*** Update File: {edited}\n",
        "tool_response": {"status": "ok"},
    }

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "stackemic.tooling.agent_hook",
            "opencode-post-tool-use",
        ],
        cwd=tmp_path,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in json.loads(completed.stdout)["diagnostics"]


def test_run_codex_post_tool_use_hook_uses_source_only_analysis_when_metadata_is_unconfigured(
    tmp_path: Path,
    monkeypatch,
) -> None:
    for name in (
        "STACKEMIC_METADATA_MODULE",
        "STACKEMIC_METADATA_SYMBOL",
        "STACKEMIC_METADATA_IMPORT_PATHS",
        "STACKEMIC_METADATA_TIMEOUT_MS",
        "STACKEMIC_METADATA_ARTIFACTS_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    edited = tmp_path / "models.py"
    edited.write_text(
        "from stackemic import BaseModel\n\nclass User(BaseModel):\n    name: str\n",
        encoding="utf-8",
    )

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "write",
            "tool_input": {"path": str(edited)},
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
    )

    assert output == ""


def test_codex_hook_uses_resilient_metadata_timeout_default(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("STACKEMIC_METADATA_TIMEOUT_MS", raising=False)
    assert _analyzer_config(tmp_path).metadata_timeout_ms == 10_000

    monkeypatch.setenv("STACKEMIC_METADATA_TIMEOUT_MS", "invalid")
    assert _analyzer_config(tmp_path).metadata_timeout_ms == 10_000


def test_codex_hook_parses_explicit_metadata_import_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "STACKEMIC_METADATA_IMPORT_PATHS",
        os.pathsep.join(("src", "plugins/src")),
    )

    assert _analyzer_config(tmp_path).metadata_import_paths == ("src", "plugins/src")


def test_run_codex_post_tool_use_hook_analyzes_local_import_application_modules(
    tmp_path: Path,
) -> None:
    edited = tmp_path / "routes.py"
    edited.write_text("from local_models import User\n", encoding="utf-8")

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "write",
            "tool_input": {"path": "routes.py"},
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
        run_diagnostics=lambda paths, cwd: (_diagnostic(paths[0]),),
    )

    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in json.loads(output)["reason"]


def test_run_codex_post_tool_use_hook_analyzes_an_orbit_module(tmp_path: Path) -> None:
    edited = tmp_path / "app.py"
    edited.write_text(
        "from stackemic import Orbit\n\napp = Orbit(Runs, Reviews)\n",
        encoding="utf-8",
    )

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "write",
            "tool_input": {"path": "app.py"},
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
        run_diagnostics=lambda paths, cwd: (_diagnostic(paths[0]),),
    )

    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in json.loads(output)["reason"]


def test_format_diagnostic_block_uses_relative_paths(tmp_path: Path) -> None:
    edited = tmp_path / "nested" / "app.py"
    edited.parent.mkdir()
    edited.write_text("from stackemic import BaseModel\n", encoding="utf-8")

    block = format_diagnostic_block((edited,), tmp_path, (_diagnostic(edited),))

    assert block == (
        "Stackemic diagnostics after editing nested/app.py:\n"
        "- ERROR STACKEMIC_ENDPOINT_SELF_REQUIRED nested/app.py:3:5: "
        "Endpoint methods must declare self as the first parameter."
    )


def test_run_codex_post_tool_use_hook_analyzes_multiple_files_once(tmp_path: Path) -> None:
    first = tmp_path / "runs.py"
    second = tmp_path / "reviews.py"
    source = "from stackemic import BaseModel, Stack\n\nclass Item(Stack(BaseModel)):\n    pass\n"
    first.write_text(source, encoding="utf-8")
    second.write_text(source, encoding="utf-8")
    calls: list[tuple[Path, ...]] = []

    def run(paths: tuple[Path, ...], cwd: Path):
        calls.append(paths)
        return (_diagnostic(first), _diagnostic(first))

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "apply_patch",
            "tool_input": {
                "command": (f"*** Update File: {first.name}\n*** Update File: {second.name}\n")
            },
            "tool_response": {"status": "ok"},
        },
        cwd=tmp_path,
        run_diagnostics=run,
    )

    assert calls == [(second.resolve(), first.resolve())]
    assert json.loads(output)["reason"].count("STACKEMIC_ENDPOINT_SELF_REQUIRED") == 1


def test_run_codex_post_tool_use_hook_uses_linked_worktree_root_not_outer_cwd(
    tmp_path: Path,
) -> None:
    outer_cwd = tmp_path / "outer"
    worktree = tmp_path / "linked"
    outer_cwd.mkdir()
    worktree.mkdir()
    (worktree / ".git").write_text(
        "gitdir: /tmp/repository/.git/worktrees/linked\n",
        encoding="utf-8",
    )
    edited = worktree / "app.py"
    edited.write_text(
        "from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )
    roots: list[Path] = []

    def run(paths: tuple[Path, ...], root: Path):
        roots.append(root)
        return (_diagnostic(paths[0]),)

    output = run_codex_post_tool_use_hook(
        {
            "tool_name": "write",
            "tool_input": {"path": str(edited)},
            "tool_response": {"status": "ok"},
        },
        cwd=outer_cwd,
        run_diagnostics=run,
    )

    assert roots == [worktree.resolve()]
    assert "app.py:3:5" in json.loads(output)["reason"]
