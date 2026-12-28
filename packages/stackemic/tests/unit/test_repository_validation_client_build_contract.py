from __future__ import annotations

from pathlib import Path

import yaml


def test_repository_validation_builds_all_client_packages_before_python_tests() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow_path = root / ".github/workflows/reusable-validate.yml"
    workflow = yaml.load(workflow_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["repository-validation"]
    steps = job["steps"]
    names = [step.get("name", "") for step in steps]

    assert "Set up Node" in names
    assert "Install supported npm" in names
    assert "Build TypeScript client packages" in names
    assert names.index("Set up Node") < names.index("Build TypeScript client packages")
    assert names.index("Install supported npm") < names.index("Build TypeScript client packages")
    assert names.index("Build TypeScript client packages") < names.index("Run Python tests")

    node_setup = steps[names.index("Set up Node")]
    assert node_setup["uses"] == "actions/setup-node@60edb5dd545a775178f52524783378180af0d1f8"
    assert node_setup["with"]["node-version"] == "24.18"
    assert steps[names.index("Install supported npm")]["run"] == ("npm install --global npm@11.5.1")

    build = steps[names.index("Build TypeScript client packages")]["run"]
    commands = [
        "npm ci --prefix packages/clients/typescript",
        "npm ci --prefix packages/adapters/webmcp/client/typescript",
        "npm ci --prefix packages/clients/plugins/tanstack",
        "npm run build --prefix packages/clients/typescript --silent",
        "npm run build --prefix packages/adapters/webmcp/client/typescript --silent",
        "npm run build --prefix packages/clients/plugins/tanstack --silent",
    ]
    positions = [build.index(command) for command in commands]
    assert positions == sorted(positions)

    architecture_test = (
        root / "packages/stackemic/tests/unit/test_adapter_package_architecture.py"
    ).read_text(encoding="utf-8")
    assert "assert (package_root / export_path[2:]).is_file()" in architecture_test
    assert "if not dist" not in architecture_test
