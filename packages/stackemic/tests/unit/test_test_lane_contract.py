from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

from tools.test_lanes import lane_for_test_path


def test_directory_paths_authoritatively_select_test_lanes() -> None:
    assert lane_for_test_path("packages/stackemic/tests/unit/test_probe.py") == "unit"
    assert lane_for_test_path("packages/stackemic/tests/integration/test_probe.py") == "integration"
    assert (
        lane_for_test_path("packages/adapters/starlette/tests/integration/test_probe.py")
        == "integration"
    )
    assert lane_for_test_path("packages/stackemic/tests/e2e/test_probe.py") == "e2e"
    assert lane_for_test_path("packages/stackemic/tests/benchmarks/test_probe.py") == "benchmark"


def test_makefile_exposes_disjoint_test_lanes() -> None:
    root = Path(__file__).resolve().parents[4]
    makefile = (root / "Makefile").read_text(encoding="utf-8")

    assert '-m "not integration and not e2e and not benchmark"' in makefile
    assert 'MAINTAINED_PYTEST_ARGS := -m "not benchmark and not e2e"' in makefile
    assert "$(PYTEST) $(MAINTAINED_PYTEST_ARGS)" in makefile
    test_all = makefile.split("test-all:\n", 1)[1].split("\n\n", 1)[0]
    assert test_all.splitlines() == [
        "\t$(MAKE) test",
        "\t$(MAKE) test-e2e",
        "\t$(MAKE) test-webmcp-e2e",
    ]
    assert (
        "test: ensure-python-test-env ensure-typescript-install ensure-typescript-build" in makefile
    )
    assert "test: export STACKEMIC_REQUIRE_OPTIONAL_TESTS = 1" in makefile
    assert "\t$(UV) sync --locked --all-packages --all-extras" in makefile
    assert "test-integration:" in makefile
    assert "test-e2e: ensure-typescript-install ensure-typescript-build" in makefile
    assert "test-webmcp-e2e: ensure-typescript-install ensure-typescript-build" in makefile
    assert "test-webmcp-native-e2e: ensure-typescript-install ensure-typescript-build" in makefile
    assert "cd $(TYPESCRIPT_DIR) && npm run build" in makefile
    assert "cd $(TYPESCRIPT_DIR) && npm run test:e2e:webmcp" in makefile
    assert "cd $(TYPESCRIPT_DIR) && npm run test:e2e:webmcp:native" in makefile
    assert "$(PYTEST) -m e2e" in makefile
    benchmark_lane = makefile.split("test-benchmarks:\n", 1)[1].split("\n\n", 1)[0]
    assert "STACKEMIC_RUN_BENCHMARKS=1 $(PYTEST)" in benchmark_lane


def test_python_e2e_subprocesses_have_timeouts() -> None:
    root = Path(__file__).resolve().parents[4]
    violations: list[str] = []
    for path in sorted((root / "packages/stackemic/tests/e2e").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if not (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
                and node.func.attr in {"run", "Popen", "check_output"}
            ):
                continue
            if node.func.attr == "Popen":
                # Popen has no timeout parameter; its lifetime must be bounded by timed waits.
                if ".wait(timeout=" not in path.read_text(encoding="utf-8"):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}")
                continue
            if not any(keyword.arg == "timeout" for keyword in node.keywords):
                violations.append(f"{path.relative_to(root)}:{node.lineno}")

    assert violations == []


def test_ci_prepares_typescript_before_isolated_python_e2e() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow = (root / ".github/workflows/reusable-validate.yml").read_text(encoding="utf-8")

    assert '-m "not benchmark and not e2e"' in workflow
    assert "python-e2e:" in workflow
    e2e_job = workflow.split("  python-e2e:", 1)[1].split("\n  free-threaded-validation:", 1)[0]
    e2e_index = e2e_job.index("python -m pytest -m e2e")
    for package in (
        "packages/clients/typescript",
        "packages/adapters/webmcp/client/typescript",
        "packages/clients/plugins/tanstack",
    ):
        assert e2e_job.index(f"npm run build --prefix {package} --silent") < e2e_index
    assert e2e_job.index("playwright install --with-deps chromium") < e2e_job.index(
        "npm run test:e2e:webmcp"
    )
    assert e2e_job.index("playwright install --with-deps chrome") < e2e_job.index(
        "npm run test:e2e:webmcp:native"
    )
    assert "timeout-minutes:" in e2e_job


def test_webmcp_playwright_uses_the_hermetic_runner() -> None:
    root = Path(__file__).resolve().parents[4]
    package = json.loads(
        (root / "packages/clients/typescript/package.json").read_text(encoding="utf-8")
    )

    assert package["scripts"]["test:e2e:webmcp"] == "node tests/e2e/webmcp/run.mjs"
    assert package["scripts"]["test:e2e:webmcp:native"] == (
        "STACKEMIC_WEBMCP_NATIVE=1 node tests/e2e/webmcp/run.mjs --grep native"
    )
    assert (root / "packages/clients/typescript/tests/e2e/webmcp/run.mjs").is_file()


def test_webmcp_wpt_workflow_is_pinned_and_scheduled() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow = (root / ".github/workflows/webmcp-wpt.yml").read_text(encoding="utf-8")

    assert "schedule:" in workflow
    assert "workflow_dispatch:" in workflow
    assert "repository: web-platform-tests/wpt" in workflow
    assert "ref: 9b76e02313b0078f2808cb3065a84c1b450b4f8f" in workflow
    assert "--binary-arg=--enable-experimental-web-platform-features" in workflow
    assert "--log-wptreport=wptreport.json" in workflow
    assert "webmcp/" in workflow


def test_pytest_collection_applies_directory_lanes() -> None:
    root = Path(__file__).resolve().parents[4]
    cases = (
        (
            "integration",
            "packages/stackemic/tests/integration/test_request_timeout_integration.py",
        ),
        ("e2e", "packages/stackemic/tests/e2e/test_js_client_live_calls.py"),
        (
            "not integration and not e2e and not benchmark",
            "packages/adapters/starlette/tests/test_vectors_lancedb_routes.py",
        ),
    )
    for marker, path in cases:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "-m", marker, path],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert Path(path).name in result.stdout
