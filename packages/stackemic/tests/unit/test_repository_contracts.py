from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
PUBLISHED_PACKAGE_ROOTS = (
    "packages/stackemic",
    "packages/distributions/stackemic",
    "packages/adapters/cli",
    "packages/adapters/fastapi",
    "packages/adapters/fastmcp",
    "packages/adapters/starlette",
    "packages/adapters/swagger",
    "packages/plugins/auth",
    "packages/plugins/caching",
    "packages/plugins/audit",
    "packages/plugins/events",
    "packages/plugins/idempotency",
    "packages/plugins/logging",
    "packages/plugins/middleware",
    "packages/plugins/ratelimit",
    "packages/plugins/soft_delete",
    "packages/adapters/lancedb",
    "packages/adapters/sqlite_vectors",
    "packages/plugins/telemetry",
    "packages/plugins/timestamps",
    "packages/orbits/commands",
    "packages/orbits/files",
    "packages/orbits/git",
    "packages/orbits/projects",
    "packages/tooling/language-server",
    "packages/tooling/mcp-server",
)


def _read_workflow(name: str) -> dict:
    path = ROOT / ".github" / "workflows" / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _workflow_on_block(workflow: dict) -> dict:
    if "on" in workflow:
        return workflow["on"]
    if True in workflow:  # PyYAML YAML-1.1 treats "on" as boolean true.
        return workflow[True]
    raise KeyError("workflow 'on' block not found")


def _supported_python_versions() -> list[str]:
    pyproject = ROOT / "packages" / "stackemic" / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    versions = []
    for classifier in data["project"]["classifiers"]:
        if classifier.startswith("Programming Language :: Python :: 3."):
            versions.append(classifier.rsplit(" ", 1)[1])
    return sorted(set(versions))


def test_python_support_matrix_matches_pyproject() -> None:
    expected = _supported_python_versions()
    workflow = _read_workflow("matrix-tests.yml")
    actual = sorted(workflow["jobs"]["test"]["strategy"]["matrix"]["python-version"])
    assert actual == expected


def test_reusable_validate_covers_all_supported_python_versions() -> None:
    expected = _supported_python_versions()
    workflow = _read_workflow("reusable-validate.yml")
    for job in ("repository-validation", "python-tests", "python-coverage"):
        versions = workflow["jobs"][job]["strategy"]["matrix"]["python-version"]
        assert sorted(versions) == expected, job


def test_an_intel_mac_installs_and_tests_the_sqlite_vector_backend() -> None:
    job = _read_workflow("reusable-validate.yml")["jobs"]["macos-intel-vector-validation"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])

    assert job["runs-on"] == "macos-15-intel"
    assert "--only-binary numpy" in commands
    assert "./packages/adapters/sqlite_vectors" in commands
    assert "pytest packages/adapters/sqlite_vectors/tests" in commands
    assert "x86_64" in commands


def test_published_python_packages_share_the_supported_python_window() -> None:
    expected = _supported_python_versions()
    assert expected == ["3.11", "3.12", "3.13", "3.14"]

    for package_root in PUBLISHED_PACKAGE_ROOTS:
        data = tomllib.loads((ROOT / package_root / "pyproject.toml").read_text(encoding="utf-8"))
        actual = sorted(
            classifier.rsplit(" ", 1)[1]
            for classifier in data["project"]["classifiers"]
            if classifier.startswith("Programming Language :: Python :: 3.")
        )
        assert actual == expected, package_root


def test_registry_tokens_work_only_for_the_named_first_release() -> None:
    """A registry accepts trusted publishing only for a project that it already knows."""

    first = "github.ref_name == format('v{0}', vars.FIRST_RELEASE_VERSION)"
    jobs = _read_workflow("release.yml")["jobs"]
    for name in ("publish-foundation", "publish-core", "publish-optional"):
        [publish] = [
            step for step in jobs[name]["steps"] if "gh-action-pypi-publish" in step.get("uses", "")
        ]
        assert publish["with"]["password"] == (
            f"${{{{ {first} && secrets.PYPI_FIRST_RELEASE_TOKEN || '' }}}}"
        )
    [npm] = [step for step in jobs["publish-npm"]["steps"] if "npm publish" in step.get("run", "")]
    assert npm["env"] == {
        "FIRST_RELEASE_TOKEN": f"${{{{ {first} && secrets.NPM_FIRST_RELEASE_TOKEN || '' }}}}"
    }
    checks = {step.get("name"): step for step in jobs["verify-python"]["steps"]}
    attestation = checks["Verify every PyPI Trusted Publisher attestation"]
    assert attestation["if"] == f"${{{{ !({first}) }}}}"
    warning = checks["Warn that the first release has no PyPI attestations"]
    assert warning["if"] == f"${{{{ {first} }}}}"
    assert "::warning" in warning["run"]

    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"secrets\.\w*(PYPI|NPM|NODE)", line):
                assert first in line, f"{path.name}: {line.strip()}"


def test_release_npm_publishes_each_exact_tarball_with_provenance() -> None:
    workflow_text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert (
        "for project in @lunisticai/stackemic @lunisticai/stackemic-webmcp @lunisticai/stackemic-tanstack @lunisticai/stackemic-devtools"
        in workflow_text
    )
    assert 'TARBALLS=("$GITHUB_WORKSPACE"/publish-npm/"$stem"-[0-9]*.tgz)' in workflow_text
    assert 'test "${#TARBALLS[@]}" -eq 1' in workflow_text
    assert 'npm publish "${TARBALLS[0]}" --provenance --access public' in workflow_text


def test_benchmarks_workflow_runs_only_on_demand() -> None:
    workflow = _read_workflow("benchmarks.yml")
    assert set(_workflow_on_block(workflow)) == {"workflow_dispatch"}


def test_release_python_smokes_all_supported_versions_before_single_publish() -> None:
    expected = _supported_python_versions()
    workflow = _read_workflow("release.yml")
    jobs = workflow["jobs"]

    smoke = jobs["smoke-python"]
    smoke_versions = sorted(smoke["strategy"]["matrix"]["python-version"])
    assert smoke_versions == expected
    assert smoke["needs"] == ["materialize", "attest"]

    publish = jobs["publish-foundation"]
    assert "strategy" not in publish
    assert publish["needs"] == ["release-gate"]


def test_generated_artifacts_are_absent_from_repository_tree() -> None:
    result = subprocess.run(
        [
            "git",
            "ls-files",
            "packages/stackemic/src/stackemic.egg-info/**",
            "packages/stackemic/tests/**/__pycache__/**",
            "packages/adapters/**/__pycache__/**",
            "packages/clients/typescript/**/__pycache__/**",
            "packages/apps/devtools/**/__pycache__/**",
            "tools/__pycache__/**",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == ""


def test_packages_tree_has_no_tracked_pycache_directories() -> None:
    result = subprocess.run(
        [
            "git",
            "ls-files",
            "packages/**/__pycache__/**",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == ""


def test_typescript_dist_public_entries_reference_existing_chunks() -> None:
    dist = ROOT / "packages" / "clients" / "typescript" / "dist"
    if not dist.exists():
        return

    entries = ("browser.js", "node.js", "vite.js", "cli.js")
    assert not (dist / "index.js").exists()
    assert all((dist / entry).is_file() for entry in entries)

    missing: list[str] = []
    for javascript in dist.glob("*.js"):
        source = javascript.read_text(encoding="utf-8")
        for reference in re.findall(r"""["'](\./[^"']+\.js)["']""", source):
            dependency = javascript.parent / reference
            if not dependency.is_file():
                missing.append(f"{javascript.name}: {reference}")
    assert missing == []


def test_pre_commit_config_installs_repo_hygiene_hooks() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    repos = config["repos"]
    hook_ids = {hook["id"] for repo in repos for hook in repo.get("hooks", [])}
    assert "ruff" in hook_ids
    assert "ruff-format" in hook_ids
    assert "actionlint" in hook_ids
    assert "check-mypy-policy" in hook_ids
    assert "check-documentation" in hook_ids
    assert all(hook.get("language") != "system" for repo in repos for hook in repo.get("hooks", []))


def test_typescript_application_typechecks_include_tests() -> None:
    for application in ("devtools", "vscode"):
        application_root = ROOT / "packages" / "apps" / application
        package = json.loads((application_root / "package.json").read_text(encoding="utf-8"))
        test_config = application_root / "tsconfig.test.json"

        assert test_config.is_file(), application
        assert "tsconfig.test.json" in package["scripts"]["typecheck"], application
        test_compiler = json.loads(test_config.read_text(encoding="utf-8"))
        assert "tests" in test_compiler["include"], application


def test_devtools_lint_uses_type_information_and_forbids_explicit_any() -> None:
    application_root = ROOT / "packages" / "apps" / "devtools"
    package = json.loads((application_root / "package.json").read_text(encoding="utf-8"))
    lint_config = (application_root / "eslint.config.js").read_text(encoding="utf-8")

    assert "typescript-eslint" in package["devDependencies"]
    assert "recommendedTypeChecked" in lint_config
    assert "tsconfig.test.json" in lint_config
    assert "@typescript-eslint/no-explicit-any" in lint_config


def test_reusable_validate_runs_the_free_threaded_lane() -> None:
    job = _read_workflow("reusable-validate.yml")["jobs"]["free-threaded-validation"]
    commands = "\n".join(str(step.get("run", "")) for step in job["steps"])

    assert job["timeout-minutes"] > 0
    assert "uv python install 3.14t" in commands
    assert "--python 3.14t" in commands
    assert "test_free_threaded_server.py" in commands
