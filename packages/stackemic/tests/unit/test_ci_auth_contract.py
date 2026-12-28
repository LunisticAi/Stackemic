from __future__ import annotations

import json
import re
from pathlib import Path


class Test:
    def _read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def _project_extras(self, pyproject_text: str) -> set[str]:
        section = pyproject_text.split("[project.optional-dependencies]", 1)[1]
        extras = set()
        for line in section.splitlines():
            if line.startswith("["):
                break
            match = re.match(r"^([a-zA-Z0-9_-]+)\s*=", line.strip())
            if match:
                extras.add(match.group(1))
        return extras

    def _workflow_extras(self, workflow_text: str) -> set[str]:
        return set(re.findall(r"--extra\s+([a-zA-Z0-9_-]+)", workflow_text))

    def _assert_actions_are_sha_pinned(self, workflow_text: str) -> None:
        for action_ref in re.findall(r"uses:\s+([^\s]+)", workflow_text):
            if action_ref.startswith("./"):
                continue
            assert re.match(r"^[^@]+@[0-9a-f]{40}$", action_ref), (
                f"workflow action is not SHA pinned: {action_ref}"
            )

    def test_python_ci_and_matrix_install_include_all_extra(self) -> None:
        root = Path(__file__).resolve().parents[4]
        release = root / ".github/workflows/release.yml"
        reusable = root / ".github/workflows/reusable-validate.yml"
        matrix = root / ".github/workflows/matrix-tests.yml"
        lock = root / "uv.lock"

        release_text = self._read(release)
        reusable_text = self._read(reusable)
        matrix_text = self._read(matrix)
        lock_text = self._read(lock)

        assert "uses: ./.github/workflows/reusable-validate.yml" in release_text
        assert "--extra all" in reusable_text
        assert "--extra all" in matrix_text
        assert "--extra auth" not in reusable_text
        assert "--extra auth" not in matrix_text
        assert "--extra telemetry" not in reusable_text
        assert "--extra telemetry" not in matrix_text
        assert "python -m pytest" in reusable_text
        assert "python -m pytest" in matrix_text
        assert "npm run lint --silent" in reusable_text
        assert "npm run typecheck --silent" in reusable_text
        assert "npm test --silent -- --coverage" in reusable_text
        assert "npm run test:e2e" in reusable_text
        assert 'name = "pyjwt"' in lock_text
        assert 'name = "stackemic-auth"' in lock_text
        assert "metrics" not in reusable_text
        assert "metrics" not in matrix_text
        assert "pytest -q tests" not in reusable_text
        assert "pytest -q tests" not in matrix_text

    def test_js_typecheck_and_coverage_contracts(self) -> None:
        root = Path(__file__).resolve().parents[4]
        validation_text = self._read(root / ".github/workflows/reusable-validate.yml")
        ts_package_text = self._read(root / "packages/clients/typescript/package.json")
        devtools_package_text = self._read(root / "packages/apps/devtools/package.json")
        ts_vitest_text = self._read(root / "packages/clients/typescript/vitest.config.ts")
        devtools_vitest_text = self._read(root / "packages/apps/devtools/vitest.config.ts")

        assert '"typecheck": "tsc --noEmit"' in ts_package_text
        devtools_package = json.loads(devtools_package_text)
        assert "tsc --noEmit --project tsconfig.json" in devtools_package["scripts"]["typecheck"]
        assert (
            "tsc --noEmit --project tsconfig.test.json" in devtools_package["scripts"]["typecheck"]
        )
        assert "lines: 90" in ts_vitest_text
        assert "statements: 90" in ts_vitest_text
        assert "functions: 90" in ts_vitest_text
        assert "branches: 85" in ts_vitest_text
        assert "lines: 80" in devtools_vitest_text
        assert "statements: 80" in devtools_vitest_text
        assert "functions: 80" in devtools_vitest_text
        assert "branches: 75" in devtools_vitest_text
        assert "Run TS client typecheck" in validation_text
        assert "Run TS client tests with coverage" in validation_text
        assert "Run DevTools typecheck" in validation_text
        assert "Run DevTools tests with coverage" in validation_text

    def test_auth_runtime_tests_are_in_python_test_selection(self) -> None:
        pyproject = Path(__file__).resolve().parents[4] / "pyproject.toml"
        text = self._read(pyproject)
        assert '"packages/stackemic/tests"' in text
        assert '"stackemic/tests"' not in text

    def test_router_openapi_workflow_uses_only_declared_extras(self) -> None:
        root = Path(__file__).resolve().parents[4]
        pyproject_text = self._read(root / "packages/distributions/stackemic/pyproject.toml")
        router_workflow_text = self._read(root / ".github/workflows/router-openapi.yml")

        available_extras = self._project_extras(pyproject_text)
        referenced_extras = self._workflow_extras(router_workflow_text)
        assert referenced_extras <= available_extras

    def test_release_workflows_are_sha_pinned(self) -> None:
        root = Path(__file__).resolve().parents[4]
        release_text = self._read(root / ".github/workflows/release.yml")

        self._assert_actions_are_sha_pinned(release_text)
        assert (
            release_text.count(
                "pypa/gh-action-pypi-publish@cef221092ed1bacb1cc03d23a2d87d1d172e277b"
            )
            == 3
        )

    def test_typescript_publish_files_exist(self) -> None:
        root = Path(__file__).resolve().parents[4]
        package_json_path = root / "packages/clients/typescript/package.json"
        package_json = json.loads(self._read(package_json_path))
        typescript_root = package_json_path.parent

        scripts = package_json.get("scripts", {})
        for rel_path in package_json.get("files", []):
            if rel_path == "wasm":
                # wasm-pack builds the iroh WebAssembly module only when the package is
                # published, so the folder exists only after that build.
                assert "npm run build:wasm" in scripts.get("prepublishOnly", "")
                assert "--out-dir ../../wasm" in scripts.get("build:wasm", "")
                continue
            assert (typescript_root / rel_path).exists(), f"Missing publish file: {rel_path}"
