from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.release_bundle import EXPECTED_PYTHON_PROJECTS, NPM_PROJECTS, PYTHON_PROJECT_STAGES


def _load_workflow(path: Path) -> dict:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert isinstance(data, dict)
    return data


def _setup_node_versions(workflow: dict) -> list[str]:
    return [
        step["with"]["node-version"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/setup-node@")
    ]


def test_release_workflow_is_one_coordinated_immutable_train() -> None:
    root = Path(__file__).resolve().parents[4]
    release_path = root / ".github/workflows/release.yml"

    assert release_path.exists()
    assert not (root / ".github/workflows/release-python.yml").exists()
    assert not (root / ".github/workflows/release-npm.yml").exists()

    release = _load_workflow(release_path)
    jobs = release["jobs"]
    assert release["on"]["push"]["tags"] == ["v*.*.*"]
    assert release["concurrency"]["group"] == "stackemic-release-${{ github.ref }}"
    assert release["concurrency"]["cancel-in-progress"] == "false"
    assert jobs["validate"]["uses"] == "./.github/workflows/reusable-validate.yml"
    assert jobs["container-baseline"]["uses"] == "./.github/workflows/container-baseline.yml"
    assert set(jobs["materialize"]["needs"]) == {
        "reservation",
        "validate",
        "container-baseline",
        "codeql",
        "secret-scanning",
        "dependency-governance",
        "warnings",
        "scorecards",
    }
    assert jobs["attest"]["needs"] == ["materialize"]
    assert jobs["attest-vscode"]["needs"] == ["vscode-artifacts"]
    assert jobs["smoke-python"]["needs"] == ["materialize", "attest"]
    assert jobs["smoke-sdist"]["needs"] == ["materialize", "attest"]
    assert jobs["smoke-npm"]["needs"] == ["materialize", "attest"]
    assert set(jobs["release-gate"]["needs"]) == {
        "smoke-python",
        "smoke-sdist",
        "smoke-npm",
        "vscode-artifacts",
        "attest",
        "attest-vscode",
        "container-publish",
    }
    assert jobs["publish-foundation"]["needs"] == ["release-gate"]
    assert jobs["verify-foundation"]["needs"] == ["publish-foundation"]
    assert jobs["publish-core"]["needs"] == ["verify-foundation"]
    assert jobs["verify-core"]["needs"] == ["publish-core"]
    assert jobs["publish-optional"]["needs"] == ["verify-core"]
    assert jobs["verify-python"]["needs"] == ["publish-optional"]
    assert jobs["publish-npm"]["needs"] == ["verify-python"]
    assert jobs["verify-npm"]["needs"] == ["publish-npm"]
    assert jobs["verify-downstream-python"]["needs"] == ["verify-python"]
    assert jobs["verify-downstream-node"]["needs"] == ["verify-npm"]
    assert jobs["verify-public-lock"]["needs"] == ["verify-python"]
    assert jobs["complete"]["permissions"]["contents"] == "write"
    assert jobs["complete"]["concurrency"] == {
        "group": "stackemic-release-promotion",
        "cancel-in-progress": "false",
    }
    complete_steps = jobs["complete"]["steps"]
    assert complete_steps[0]["with"]["ref"] == "${{ github.sha }}"
    publish_release = next(
        step
        for step in complete_steps
        if step.get("name") == "Publish the fully verified coordinated GitHub Release"
    )
    assert publish_release["env"]["GH_REPO"] == "${{ github.repository }}"

    release_text = release_path.read_text(encoding="utf-8")
    assert "github.event.release.tag_name" not in release_text
    assert "RELEASE_TAG: ${{ github.ref_name }}" in release_text
    assert 'echo "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" >> "$GITHUB_ENV"' in release_text
    assert "tools/check_release_versions.py" in release_text
    assert release_text.count("tools/check_release_tag.py") == 6
    assert "tools/check_release_packages.py" in release_text
    assert "--outdir dist-release/python" in release_text
    assert "python -m twine check dist-release/python/*" in release_text
    assert release_text.count("npm pack --json --ignore-scripts --pack-destination") == 4
    assert 'test "${#TARBALLS[@]}" -eq 4' in release_text
    assert "./node_modules/.bin/stackemic-devtools --help" in release_text
    assert "tools.release_bundle create" in release_text
    assert "tools.release_bundle archive" in release_text
    assert "tools.release_bundle extract" in release_text
    assert "gh release upload" in release_text
    assert "DIGEST_NAME" in release_text
    assert "reservation-state" in release_text
    assert "sha256sum -c" in release_text
    assert "--clobber" not in release_text
    assert "actions/attest@" in release_text
    assert "sbom-path:" in release_text
    assert "gh attestation verify" in release_text
    assert '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/release.yml"' in release_text
    assert '--source-ref "refs/tags/$RELEASE_TAG"' in release_text
    assert '--source-digest "$RELEASE_COMMIT"' in release_text
    assert '--predicate-type "https://slsa.dev/provenance/v1"' in release_text
    assert '--predicate-type "https://spdx.dev/Document/v2.3"' in release_text
    assert '"pypi-attestations==0.0.30"' in release_text
    assert "tools.verify_pypi_provenance" in release_text
    assert "npm publish" in release_text
    assert "--provenance" in release_text
    assert "npm audit signatures" in release_text
    assert "uv lock --no-sources" in release_text
    assert 'package["source"] == {"virtual": "."}' in release_text
    assert 'set(package["source"]) == {"registry"}' in release_text
    assert 'for package in lock["package"]' in release_text
    assert "assert {stackemic[name] for name in requested} == {version}" in release_text
    assert "--index-url https://pypi.org/simple" in release_text
    assert "UV_DEFAULT_INDEX: https://pypi.org/simple" in release_text
    assert "PIP_CONFIG_FILE: /dev/null" in release_text
    assert "for extra in async fastapi http mcp production starlette" in release_text
    assert "skip-existing" not in release_text
    assert "release-bundle" in release_text
    assert "release-attestation-subjects" in release_text
    assert "plan-python --stage foundation" in release_text
    assert "verify-python --stage foundation" in release_text
    assert "plan-npm --outdir publish-npm" in release_text
    assert "verify-npm --urls-output npm-urls.txt" in release_text
    assert "tools/check_release_promotion.py" in release_text
    assert 'gh release edit "$RELEASE_TAG" --draft=false --latest' in release_text
    assert "LIVE_TAG_COMMIT" not in release_text
    assert '"stackemic==${RELEASE_TAG#v}"' in release_text
    for project in (
        "stackemic-core",
        "stackemic-audit",
        "stackemic-events",
        "stackemic-logging",
        "stackemic-middleware",
        "stackemic-ratelimit",
        "stackemic-soft-delete",
        "stackemic-timestamps",
        "stackemic-commands",
        "stackemic-files",
        "stackemic-git",
        "stackemic-projects",
        "stackemic-auth",
        "stackemic-caching",
        "stackemic-idempotency",
        "stackemic-telemetry",
        "stackemic-cli",
        "stackemic-fastapi",
        "stackemic-fastmcp",
        "stackemic-lancedb",
        "stackemic-sqlite-vectors",
        "stackemic-webmcp",
        "stackemic-lsp",
        "stackemic-mcp",
        "stackemic-starlette",
        "stackemic-swagger",
    ):
        assert f'"{project}==${{RELEASE_TAG#v}}"' in release_text

    for job_name in ("publish-foundation", "publish-core", "publish-optional"):
        assert jobs[job_name]["environment"] == "pypi"
        assert jobs[job_name]["permissions"]["id-token"] == "write"
    assert jobs["publish-npm"]["environment"] == "npm"
    assert jobs["publish-npm"]["permissions"]["id-token"] == "write"
    assert set(_setup_node_versions(release)) == {"24.18"}
    assert release_text.count("npm install --global npm@11.5.1") == 5

    checkout_refs = [
        step["with"]["ref"]
        for job in jobs.values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/checkout@")
        and "repository" not in step.get("with", {})
    ]
    assert checkout_refs
    assert set(checkout_refs) == {"${{ github.sha }}"}

    materialize_steps = {
        step.get("name", step.get("uses", "")): step for step in jobs["materialize"]["steps"]
    }
    materialize_names = list(materialize_steps)
    assert materialize_names.index("Install locked build tooling") < materialize_names.index(
        "Validate immutable release identity"
    )
    assert (
        "uv run python tools/check_release_versions.py"
        in materialize_steps["Validate immutable release identity"]["run"]
    )
    python_build = materialize_steps["Build all Python distributions once"]["run"]
    assert "--report build/release/dependency-closure.json" in python_build
    npm_pack = materialize_steps["Pack and inspect the exact npm artifacts in order"]["run"]
    assert npm_pack.count("npm pack --json --ignore-scripts --pack-destination") == 4
    assert npm_pack.count("tools/check_npm_pack_manifest.py") == 4
    assert "npm pack --dry-run" not in npm_pack
    for name in (
        "Generate TypeScript npm release SBOM",
        "Generate DevTools npm release SBOM",
        "Generate WebMCP npm release SBOM",
        "Generate TanStack npm release SBOM",
    ):
        assert "npm sbom --omit=dev --sbom-format=spdx" in materialize_steps[name]["run"]
    for name in (
        "Build all Python distributions once",
        "Build TypeScript client package once",
        "Build the WebAssembly module of the TypeScript client once",
        "Build WebMCP client package once",
        "Build TanStack client package once",
        "Test and lint TypeScript packages",
        "Build DevTools release gate",
        "Generate TypeScript npm release SBOM",
        "Generate DevTools npm release SBOM",
        "Pack and inspect the exact npm artifacts in order",
        "Create checksummed release manifest and SPDX SBOM",
        "Archive the immutable release bundle",
    ):
        assert materialize_steps[name]["if"] == "steps.existing.outputs.state == 'none'"
    assert (
        materialize_steps["Download the reserved immutable bundle"]["if"]
        == "steps.existing.outputs.state != 'none'"
    )
    assert materialize_steps["Download the reserved immutable bundle"]["with"] == {
        "name": "release-reservation",
        "path": "dist",
    }
    # A draft release is visible only with write access, and this job runs no project code.
    reservation = jobs["reservation"]
    assert reservation["permissions"] == {"contents": "write"}
    assert not any("checkout" in step.get("uses", "") for step in reservation["steps"])
    # The tag starts this workflow, so no draft exists on the first run. A rerun keeps the draft.
    create, assets = reservation["steps"][:2]
    assert assets["id"] == "assets"
    assert create["name"] == "Create the draft release of the tag"
    assert 'gh release view "$RELEASE_TAG"' in create["run"]
    assert 'gh release create "$RELEASE_TAG" --draft --verify-tag' in create["run"]
    assert "docs/changelog/releases/${RELEASE_TAG#v}.md?ref=$RELEASE_TAG" in create["run"]
    assert "gh release" not in "\n".join(
        step.get("run", "") for step in jobs["materialize"]["steps"]
    )
    assert (
        materialize_names.index("Build TypeScript client package once")
        < materialize_names.index("Build the WebAssembly module of the TypeScript client once")
        < materialize_names.index("Generate TypeScript npm release SBOM")
        < materialize_names.index("Pack and inspect the exact npm artifacts in order")
    )
    assert (
        materialize_steps["Prepare the immutable bundle digest"]["if"]
        == "steps.existing.outputs.state != 'complete'"
    )
    attest_steps = {
        step.get("name", step.get("uses", "")): step for step in jobs["attest"]["steps"]
    }
    attest_names = list(attest_steps)
    for name in (
        "Attest release bundle provenance",
        "Attest release bundle SBOM",
        "Attach the original immutable bundle",
    ):
        assert attest_steps[name]["if"] == "needs.materialize.outputs.reservation-state == 'none'"
    for name in (
        "Attach the immutable bundle digest",
        "Download and byte-compare the uploaded immutable bundle",
    ):
        assert (
            attest_steps[name]["if"] == "needs.materialize.outputs.reservation-state != 'complete'"
        )
    assert "Attest release bundle provenance" not in materialize_steps
    assert "Attach the immutable bundle digest" not in materialize_steps
    assert "Attach the original immutable bundle" not in materialize_steps
    assert attest_names.index("Attest release bundle provenance") < attest_names.index(
        "Attach the original immutable bundle"
    )
    assert "Verify GitHub provenance and exact bundle identity" in attest_steps

    preexisting = materialize_steps["Verify pre-existing reservation provenance"]
    assert preexisting["if"] == "steps.existing.outputs.state != 'none'"
    assert "sha256sum -c" in preexisting["run"]
    assert preexisting["run"].count("gh attestation verify") == 2
    assert materialize_names.index(
        "Download the reserved immutable bundle"
    ) < materialize_names.index("Verify pre-existing reservation provenance")
    assert materialize_names.index(
        "Verify pre-existing reservation provenance"
    ) < materialize_names.index("Verify the original immutable bundle locally")
    assert attest_names.index("Attach the immutable bundle digest") < attest_names.index(
        "Download and byte-compare the uploaded immutable bundle"
    )
    compare_step = attest_steps["Download and byte-compare the uploaded immutable bundle"]
    assert compare_step["run"].count("gh release download") == 2
    assert "cmp --silent" in compare_step["run"]
    assert "--clobber" not in compare_step["run"]

    complete_names = [step.get("name", step.get("uses", "")) for step in complete_steps]
    promotion_guard = next(
        step for step in complete_steps if step.get("name") == "Reject stale mutable promotion"
    )
    container_promotion = next(
        step for step in complete_steps if step.get("name") == "Promote verified container digest"
    )
    assert "tools/check_release_promotion.py" in promotion_guard["run"]
    assert complete_names.index("Reject stale mutable promotion") < complete_names.index(
        "Publish the fully verified coordinated GitHub Release"
    )
    assert complete_names.index(
        "Publish the fully verified coordinated GitHub Release"
    ) < complete_names.index("Promote verified container digest")
    assert 'docker push "$IMAGE_NAME:latest"' in container_promotion["run"]

    wheel_smoke = jobs["smoke-python"]
    assert wheel_smoke["strategy"]["matrix"]["python-version"] == [
        "3.11",
        "3.12",
        "3.13",
        "3.14",
    ]
    wheel_steps = {step.get("name", step.get("uses", "")): step for step in wheel_smoke["steps"]}
    resolve_wheelhouse = wheel_steps["Resolve the complete candidate dependency wheelhouse"]["run"]
    assert "release-bundle/python/*.whl" in resolve_wheelhouse
    assert "python -m pip download" in resolve_wheelhouse
    offline_install = wheel_steps["Smoke-install every exact wheel offline"]["run"]
    assert "--no-index" in offline_install
    assert "--find-links wheelhouse" in offline_install
    assert "--no-deps release-bundle/python/*.whl" not in offline_install

    downstream_steps = {
        step.get("name", step.get("uses", "")): step
        for step in jobs["verify-downstream-python"]["steps"]
    }
    root_install = downstream_steps["Install only stackemic from public PyPI"]
    assert "--no-cache-dir" in root_install["run"]
    assert root_install["run"].count('"stackemic==${RELEASE_TAG#v}"') == 1
    assert "stackemic-auth" not in root_install["run"]


def test_release_wheelhouse_activates_all_extra_from_candidate() -> None:
    root = Path(__file__).resolve().parents[4]
    release = _load_workflow(root / ".github/workflows/release.yml")
    wheel_steps = {
        step.get("name", step.get("uses", "")): step
        for step in release["jobs"]["smoke-python"]["steps"]
    }
    resolver = wheel_steps["Resolve the complete candidate dependency wheelhouse"]["run"]

    assert "FOUNDATION_WHEELS=(release-bundle/python/stackemic_core-*.whl)" in resolver
    assert 'test "${#FOUNDATION_WHEELS[@]}" -eq 1' in resolver
    assert '"${FOUNDATION_WHEELS[0]}"' in resolver


def test_release_workflow_preserves_repository_validation_contracts() -> None:
    root = Path(__file__).resolve().parents[4]
    reusable_validate = root / ".github/workflows/reusable-validate.yml"
    assert reusable_validate.exists()
    assert not (root / ".github/workflows/release-verify.yml").exists()

    ci = _load_workflow(root / ".github/workflows/ci.yml")
    validate = _load_workflow(reusable_validate)
    codeql = _load_workflow(root / ".github/workflows/codeql.yml")
    dependency_governance = _load_workflow(root / ".github/workflows/dependency-governance.yml")
    dependency_refresh = _load_workflow(root / ".github/workflows/dependency-refresh.yml")
    vscode_manifest = yaml.safe_load(
        (root / "packages/apps/vscode/package.json").read_text(encoding="utf-8")
    )

    for workflow in (validate, codeql, dependency_governance, dependency_refresh):
        assert set(_setup_node_versions(workflow)) == {"24.18"}
    assert "--target=node24" in vscode_manifest["scripts"]["build"]

    assert "push" in ci["on"]
    assert "pull_request" in ci["on"]
    assert list(ci["jobs"]) == ["check"]

    validate_steps = str(validate["jobs"]["repository-validation"]["steps"])
    test_steps = str(validate["jobs"]["python-tests"]["steps"])
    coverage_steps = str(validate["jobs"]["python-coverage"]["steps"])
    frontend_steps = str(validate["jobs"]["frontend-validation"]["steps"])
    assert "python tools/check_coverage_floor.py --print-pytest-args" in test_steps
    assert "--cov-branch" in test_steps
    assert '-m "not benchmark and not e2e"' in test_steps
    assert "python -m coverage json -o coverage.json" in coverage_steps
    assert "python tools/check_coverage_floor.py coverage.json" in coverage_steps
    assert "python tools/check_release_versions.py" in validate_steps
    assert "actions/upload-artifact@" in coverage_steps
    assert "npm run lint --silent" in frontend_steps
    assert "npm run test:e2e" in frontend_steps
    assert "--extra metrics" not in validate_steps
    assert "bash tools/no_legacy_guard.sh" in frontend_steps
    assert "npm run typecheck:vite-config" in frontend_steps

    benchmarks = _load_workflow(root / ".github/workflows/benchmarks.yml")
    benchmark_steps = str(benchmarks["jobs"]["benchmarks"]["steps"])
    assert (
        "python -m pytest packages/stackemic/tests/benchmarks "
        "packages/adapters/fastmcp/tests/benchmarks -q"
    ) in benchmark_steps
    assert "-m benchmark" not in benchmark_steps
    assert "tools/check_benchmark_results.py" in benchmark_steps

    warnings = _load_workflow(root / ".github/workflows/warnings.yml")
    warning_steps = str(warnings["jobs"]["warnings"]["steps"])
    assert 'python -m pytest -W error -m "not benchmark and not e2e" -q' in warning_steps


def test_validation_workflow_checks_the_native_relay_with_cargo() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow = _load_workflow(root / ".github/workflows/reusable-validate.yml")
    steps = workflow["jobs"]["repository-validation"]["steps"]
    step = next(step for step in steps if step.get("name") == "Validate the native MCP relay")

    assert step["working-directory"] == "packages/adapters/fastmcp/relay"
    assert "cargo fmt --check" in step["run"]
    assert "cargo clippy --locked -- -D warnings" in step["run"]
    assert "cargo test --locked" in step["run"]


def test_each_complete_install_names_every_published_python_package() -> None:
    root = Path(__file__).resolve().parents[4]
    release_text = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    requirement = r'"(stackemic[a-z-]*)==\$\{RELEASE_TAG#v\}"'
    blocks = re.finditer(rf"(?:[ ]+{requirement}(?: \\)?\n)+", release_text)
    lists = [re.findall(requirement, block.group(0)) for block in blocks]
    everything = sorted(EXPECTED_PYTHON_PROJECTS)
    core = sorted(name for name, stage in PYTHON_PROJECT_STAGES.items() if stage == "core")

    assert sorted((sorted(names) for names in lists if len(names) > 1), key=len) == [
        core,
        everything,
        everything,
        everything,
        everything,
    ]


def test_the_release_expects_one_vsix_for_each_matrix_entry() -> None:
    root = Path(__file__).resolve().parents[4]
    path = root / ".github/workflows/release.yml"
    matrix = _load_workflow(path)["jobs"]["vscode-artifacts"]["strategy"]["matrix"]
    expected = len(matrix["os"]) * len(matrix["python-version"])

    assert f"-name '*.vsix' -type f | wc -l)\" -eq {expected}" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "path",
    sorted((Path(__file__).resolve().parents[4] / ".github/workflows").glob("*.yml")),
    ids=lambda path: path.stem,
)
def test_each_job_has_a_time_limit_and_each_workflow_limits_its_token(path: Path) -> None:
    workflow = _load_workflow(path)

    assert "permissions" in workflow or all(
        "permissions" in job for job in workflow["jobs"].values()
    )
    assert [
        name
        for name, job in workflow["jobs"].items()
        if "uses" not in job and "timeout-minutes" not in job
    ] == []


@pytest.mark.parametrize(
    "path",
    sorted((Path(__file__).resolve().parents[4] / ".github/workflows").glob("*.yml")),
    ids=lambda path: path.stem,
)
def test_a_bash_script_on_windows_names_its_shell(path: Path) -> None:
    """The default shell of a Windows runner is PowerShell, which cannot run these scripts."""
    for name, job in _load_workflow(path)["jobs"].items():
        if "windows" not in f"{job.get('runs-on')} {job.get('strategy')}":
            continue
        for step in job["steps"]:
            script = step.get("run", "")
            if "\\\n" in script or "set -e" in script or "; do\n" in script:
                assert step.get("shell") == "bash", f"{name}: {step.get('name')}"


def test_release_guide_lists_every_published_package() -> None:
    root = Path(__file__).resolve().parents[4]
    guide = (root / "docs/developer/03-operations/02-releasing.md").read_text(encoding="utf-8")
    names = {str(project) for project in EXPECTED_PYTHON_PROJECTS}
    listed = set(re.findall(r"^- `(stackemic[a-z-]*)`$", guide, re.MULTILINE))

    assert listed == names
    assert f"{len(names)} Python distributions" in guide
    assert f"{2 * len(names)} Python artifacts" in guide
    assert all(f"`{project}`" in guide for project in NPM_PROJECTS)


def test_npm_publication_selects_one_tarball_for_each_package(tmp_path: Path) -> None:
    """The name of one package starts the names of the others, so a loose pattern finds four."""
    root = Path(__file__).resolve().parents[4]
    jobs = _load_workflow(root / ".github/workflows/release.yml")["jobs"]
    script = next(
        step["run"] for step in jobs["publish-npm"]["steps"] if "npm publish" in step.get("run", "")
    ).replace("${{ steps.plan.outputs.missing_projects }}", ",".join(NPM_PROJECTS))
    tarballs = tmp_path / "publish-npm"
    tarballs.mkdir()
    names = [f"{name.removeprefix('@').replace('/', '-')}-0.3.0.tgz" for name in NPM_PROJECTS]
    for name in names:
        (tarballs / name).touch()
    published = tmp_path / "published"
    npm = tmp_path / "bin" / "npm"
    npm.parent.mkdir()
    npm.write_text(f'#!/bin/sh\nbasename "$2" >> "{published}"\n', encoding="utf-8")
    npm.chmod(0o755)

    subprocess.run(
        ["bash", "-c", script],
        check=True,
        env={
            "PATH": f"{npm.parent}:/usr/bin:/bin",
            "GITHUB_WORKSPACE": str(tmp_path),
            "FIRST_RELEASE_TOKEN": "",
        },
    )

    assert sorted(published.read_text(encoding="utf-8").split()) == sorted(names)
