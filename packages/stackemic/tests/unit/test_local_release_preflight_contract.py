from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]


def test_release_check_covers_local_release_validation_lanes() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    required_targets = {
        "release-static",
        "release-python",
        "release-packages",
        "release-devtools",
        "release-vscode",
        "release-container",
        "release-security",
    }
    release_recipe = makefile.split("release-check:", 1)[1].split("\n\n", 1)[0]
    assert all(f"$(MAKE) {target}" in release_recipe for target in required_targets)
    assert "release-devtools: release-typescript" in makefile
    for command in (
        "$(MAKE) format-check",
        "tools/check_documentation.py",
        "pre-commit run actionlint --all-files",
        "tools/run_mypy.py",
        "tools/check_release_packages.py --outdir",
        "tools/check_node_toolchain.mjs",
        "git diff --quiet",
        "npm run typecheck",
        "npm run lint",
        "npm test",
        "npm run package:vsix",
        "deploy/exercise_container_baseline.sh",
        "pip-audit",
        "npm audit",
        "cyclonedx-py",
        "npm sbom",
        "check_dependency_licenses.py",
        "gitleaks",
        "trivy",
    ):
        assert command in makefile
    for publishing_command in ("npm publish", "uv publish", "twine upload", "docker push"):
        assert publishing_command not in makefile


def test_ci_and_pre_commit_use_pinned_formatter_and_workflow_checks() -> None:
    workflow = (ROOT / ".github/workflows/reusable-validate.yml").read_text(encoding="utf-8")
    pre_commit = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hook_ids = {hook["id"] for repository in pre_commit["repos"] for hook in repository["hooks"]}

    assert "python -m ruff format --check ." in workflow
    assert "python -m ruff check ." in workflow
    assert "python tools/complexity_budget.py" in workflow
    assert "pre-commit run actionlint --all-files" in workflow
    assert {"ruff", "ruff-format", "actionlint"} <= hook_ids
    assert all(
        hook.get("language") != "system"
        for repository in pre_commit["repos"]
        for hook in repository["hooks"]
    )


def test_root_mypy_and_coverage_include_language_server() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    coverage = (ROOT / "tools/check_coverage_floor.py").read_text(encoding="utf-8")
    assert '"packages/tooling/language-server/src"' in pyproject
    assert '"packages/tooling/language-server/src/stackemic_lsp"' in coverage


def test_typescript_build_guard_never_accepts_existing_stale_output() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("ensure-typescript-build:", 1)[1].split("\n\n", 1)[0]
    assert "npm run build" in recipe
    assert "if [ ! -f" not in recipe


def test_devtools_tests_disable_node_webstorage_in_favor_of_jsdom() -> None:
    package = json.loads((ROOT / "packages/apps/devtools/package.json").read_text(encoding="utf-8"))
    assert "--no-experimental-webstorage" in package["scripts"]["test"]


def test_vscode_release_seeds_pip_in_the_verifier_python() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("release-vscode:", 1)[1].split("\n\n", 1)[0]
    assert "$(PYTHON) -m ensurepip --upgrade" in recipe
    assert "PYTHON=$(CURDIR)/.venv/bin/python npm run package:vsix" in recipe


def test_no_test_functions_are_hidden_by_python_file_naming() -> None:
    hidden: list[str] = []
    for path in (ROOT / "packages").rglob("*.py"):
        if "tests" not in path.parts or path.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        if any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
            for node in ast.walk(tree)
        ):
            hidden.append(path.relative_to(ROOT).as_posix())
    assert hidden == []


def test_removed_runtime_wrappers_and_legacy_terms_are_not_discoverable() -> None:
    from stackemic.runtime.stackemic import Stackemic

    wrappers = {
        "_initialize_managed_schema_if_needed",
        "_build_intent_handler_registry",
        "_build_config",
        "_enrich_route_method_state_metadata",
        "_resolve_runtime_backend",
        "_build_adapter_outputs",
        "_build_lifespan_context",
        "_normalize_middlewares",
        "_apply_middlewares",
        "_apply_exception_handlers",
        "_apply_cors",
    }
    assert all(not hasattr(Stackemic, name) for name in wrappers)

    active_paths = (
        ROOT / "packages/stackemic/src/stackemic/tooling",
        ROOT / "packages/stackemic/src/stackemic/client",
    )
    stale: list[str] = []
    for root in active_paths:
        for path in root.rglob("*.py"):
            if re.search(r"\b(StackInstance|StackModel)\b", path.read_text(encoding="utf-8")):
                stale.append(path.relative_to(ROOT).as_posix())
    assert stale == []


def test_repository_has_no_retired_code_index_references() -> None:
    stale: list[str] = []
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.split(b"\0")
    for raw_path in tracked:
        if not raw_path:
            continue
        relative = raw_path.decode("utf-8")
        path = ROOT / relative
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        retired_name = "git" + "nexus"
        if re.search(retired_name, content, re.IGNORECASE):
            stale.append(relative)
    assert stale == []
