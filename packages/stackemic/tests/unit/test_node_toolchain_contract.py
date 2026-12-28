from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.optional_test_requirements import require_or_skip


def test_repo_uses_npm_toolchain_only() -> None:
    root = Path(__file__).resolve().parents[4]

    assert not (root / "packages/clients/typescript/pnpm-lock.yaml").exists()
    assert not (root / "packages/apps/devtools/pnpm-lock.yaml").exists()
    assert not (root / "pnpm-workspace.yaml").exists()
    assert (root / ".node-version").read_text(encoding="utf-8").strip() == "24.18.0"
    assert (root / ".nvmrc").read_text(encoding="utf-8").strip() == "24.18.0"
    assert (root / ".python-version").read_text(encoding="utf-8").strip() == "3.14.6"
    subprocess.run(
        ["git", "ls-files", "--error-unmatch", "packages/clients/typescript/package-lock.json"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "ls-files", "--error-unmatch", "packages/apps/devtools/package-lock.json"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )

    for path in [
        root / "Makefile",
        root / "CONTRIBUTING.md",
        root / "packages/apps/devtools/README.md",
        root / "packages/clients/typescript/README.md",
        root / ".github/workflows/ci.yml",
    ]:
        text = path.read_text(encoding="utf-8")
        assert "pnpm" not in text
        assert "npm install" not in text
        assert "pytest -q tests" not in text


def test_maintained_suite_runs_node_toolchain_regressions() -> None:
    root = Path(__file__).resolve().parents[4]
    makefile = (root / "Makefile").read_text(encoding="utf-8")

    assert (
        "test: ensure-python-test-env ensure-typescript-install ensure-typescript-build" in makefile
    )
    assert "test: export STACKEMIC_REQUIRE_OPTIONAL_TESTS = 1" in makefile
    assert "\t$(UV) sync --locked --all-packages --all-extras" in makefile
    assert "$(MAKE) test-node-toolchain" in makefile
    assert "test-node-toolchain:" in makefile
    assert "node --test tools/check_node_toolchain.test.mjs" in makefile


def test_makefile_selects_native_windows_commands_for_maintained_tests() -> None:
    root = Path(__file__).resolve().parents[4]
    makefile = (root / "Makefile").read_text(encoding="utf-8")

    assert "ifeq ($(OS),Windows_NT)" in makefile
    assert 'if not exist "$(TYPESCRIPT_DIR)\\node_modules"' in makefile
    assert 'cd /d "$(TYPESCRIPT_DIR)"' in makefile
    assert "RELEASE_COMPOSE_PROJECT = stackemic-release-check-$(shell $(UV) run python" in makefile
    assert "WINDOWS_MAINTAINED_TESTS :=" in makefile
    assert "packages/stackemic/tests/unit/test_cli_command_launcher.py" in makefile
    assert "packages/adapters/cli/tests/test_cli_launcher.py" in makefile
    assert (
        "test_application_runtime_singleton.py::"
        "test_installed_singleton_cli_help_uses_configured_name_not_python_c" in makefile
    )


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Make regression")
def test_typescript_install_make_target_runs_with_native_windows_make() -> None:
    root = Path(__file__).resolve().parents[4]
    make = shutil.which("make")
    if make is None:
        require_or_skip("GNU Make is not installed")

    completed = subprocess.run(
        [make, "ensure-typescript-install"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"


def test_devtools_node_typecheck_covers_node_helpers() -> None:
    root = Path(__file__).resolve().parents[4]
    config = json.loads(
        (root / "packages/apps/devtools/tsconfig.node.json").read_text(encoding="utf-8")
    )
    includes = set(config.get("include", []))
    devtools_package = json.loads(
        (root / "packages/apps/devtools/package.json").read_text(encoding="utf-8")
    )
    typescript_package = json.loads(
        (root / "packages/clients/typescript/package.json").read_text(encoding="utf-8")
    )

    assert "runtimeCatalog.ts" in includes
    assert "stackemicMiddleware.ts" in includes
    assert "chokidar" in typescript_package["dependencies"]
    assert "env-paths" in typescript_package["dependencies"]
    assert "typescript" in typescript_package["devDependencies"]
    assert "vitest" in typescript_package["devDependencies"]
    assert "eslint" in typescript_package["devDependencies"]
    assert devtools_package["dependencies"] == {}
    assert "react" in devtools_package["devDependencies"]
    assert "react-dom" in devtools_package["devDependencies"]
    assert "@vitejs/plugin-react" in devtools_package["devDependencies"]
    assert "tailwindcss" in devtools_package["devDependencies"]
    assert "typescript" in devtools_package["devDependencies"]
    assert "vite" in devtools_package["devDependencies"]
    assert "vitest" in devtools_package["devDependencies"]


def test_typescript_local_package_has_no_install_lifecycle_build() -> None:
    root = Path(__file__).resolve().parents[4]
    package = json.loads(
        (root / "packages/clients/typescript/package.json").read_text(encoding="utf-8")
    )

    assert "prepare" not in package["scripts"]
    assert package["scripts"]["build"]


def test_make_dev_never_installs_or_builds_dependencies(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    make = shutil.which("make")
    if make is None:
        require_or_skip("GNU Make is not installed")

    dry_run = subprocess.run(
        [make, "-n", "dev"], cwd=root, capture_output=True, text=True, check=True
    )
    assert "npm ci" not in dry_run.stdout
    assert "npm run build" not in dry_run.stdout
    assert "ensure-typescript-build" not in dry_run.stdout
    assert "npm run dev -- --host" in dry_run.stdout

    missing = subprocess.run(
        [make, "dev", f"DEVTOOLS_DIR={tmp_path / 'missing'}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode != 0
    assert "make devtools" in missing.stdout + missing.stderr
    assert "npm ci" not in missing.stdout + missing.stderr
    assert "npm run build" not in missing.stdout + missing.stderr


def test_make_vscode_prepares_bundled_lsp_extension() -> None:
    root = Path(__file__).resolve().parents[4]
    makefile = (root / "Makefile").read_text(encoding="utf-8")

    assert "VSCODE_DIR := packages/apps/vscode" in makefile
    assert "PROJECT ?= $(CURDIR)" in makefile
    assert "VSCODE_VSIX := $(VSCODE_DIR)/dist/stackemic-vscode.vsix" in makefile
    assert "ensure-vscode-install:" in makefile
    assert "$(VSCODE_DIR)/node_modules/.bin/vsce" in makefile
    assert "vscode:" in makefile
    assert "npm run package:vsix" in makefile
    assert '$(CODE) --install-extension "$(abspath $(VSCODE_VSIX))" --force' in makefile
    assert '$(CODE) --new-window "$(abspath $(PROJECT))"' in makefile
    assert "--folder-uri" not in makefile
    assert "--extensionDevelopmentPath" not in makefile


def test_node_manifests_pin_security_versions_and_overrides() -> None:
    root = Path(__file__).resolve().parents[4]
    devtools_package = json.loads(
        (root / "packages/apps/devtools/package.json").read_text(encoding="utf-8")
    )
    typescript_package = json.loads(
        (root / "packages/clients/typescript/package.json").read_text(encoding="utf-8")
    )
    tanstack_package = json.loads(
        (root / "packages/clients/plugins/tanstack/package.json").read_text(encoding="utf-8")
    )
    vscode_package = json.loads(
        (root / "packages/apps/vscode/package.json").read_text(encoding="utf-8")
    )

    assert "@tanstack/react-query" not in typescript_package["devDependencies"]
    assert tanstack_package["devDependencies"]["@tanstack/react-query"] == "5.107.1"
    assert typescript_package["devDependencies"]["@typescript-eslint/parser"] == "8.77.0"
    assert typescript_package["devDependencies"]["vite"] == "8.3.8"
    assert typescript_package["devDependencies"]["vitest"] == "5.1.0"

    assert devtools_package["devDependencies"]["@playwright/test"] == "1.65.1"
    assert devtools_package["devDependencies"]["@typescript-eslint/parser"] == "8.77.0"
    assert devtools_package["devDependencies"]["autoprefixer"] == "10.6.2"
    assert devtools_package["devDependencies"]["react-aria-components"] == "1.22.1"
    assert devtools_package["devDependencies"]["vite"] == "8.3.8"
    assert "vite-tsconfig-paths" not in devtools_package["devDependencies"]
    assert devtools_package["devDependencies"]["vitest"] == "5.1.0"
    assert devtools_package["devDependencies"]["zustand"] == "5.1.0"

    assert typescript_package["overrides"] == {
        "esbuild": "0.28.2",
        "rollup": "4.68.2",
        "flatted": "3.4.4",
    }
    assert devtools_package["overrides"] == {
        "rollup": "4.68.2",
        "flatted": "3.4.4",
    }
    assert vscode_package["overrides"] == {"minimatch": "11.0.22"}
