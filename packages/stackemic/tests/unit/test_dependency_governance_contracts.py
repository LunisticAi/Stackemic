from __future__ import annotations

from pathlib import Path

import yaml


def _load_workflow(path: Path) -> dict:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert isinstance(data, dict)
    return data


def test_dependency_governance_contract_is_reproducible_and_local_runbook_matches() -> None:
    root = Path(__file__).resolve().parents[4]

    workflow = _load_workflow(root / ".github/workflows/dependency-governance.yml")
    steps = workflow["jobs"]["governance"]["steps"]
    body = str(steps)

    pin_check = next(step for step in steps if step.get("name") == "Verify action pins")
    assert pin_check["run"] == "python3 tools/check_action_pins.py"
    assert pin_check["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}

    assert (
        "uv export --locked --all-extras --no-hashes --format requirements-txt --output-file build/requirements-audit.txt"
        in body
    )
    assert (
        "pip-audit -r build/requirements-audit.txt --skip-editable --no-deps --disable-pip" in body
    )
    assert "npm ci --prefix packages/clients/typescript" in body
    assert "npm ci --prefix packages/apps/devtools" in body
    assert "npm ci --prefix packages/apps/vscode" in body
    assert "npm ci --prefix examples/minimal_app/frontend" in body
    assert "npm ls --depth=0 --prefix packages/clients/typescript" in body
    assert "npm ls --depth=0 --prefix packages/apps/devtools" in body
    assert "npm ls --depth=0 --prefix packages/apps/vscode" in body
    assert "npm ls --depth=0 --prefix examples/minimal_app/frontend" in body
    assert "report_outdated packages/clients/typescript" in body
    assert "report_outdated packages/apps/devtools" in body
    assert "report_outdated packages/apps/vscode" in body
    assert "report_outdated examples/minimal_app/frontend" in body
    assert "npm audit --prefix packages/apps/vscode --audit-level=low" in body
    assert "npm audit --prefix examples/minimal_app/frontend --audit-level=low" in body
    assert "UV_PROJECT_ENVIRONMENT=build/sbom-venv uv sync --locked" in body
    assert "cyclonedx-py environment build/sbom-venv/bin/python" in body
    assert "npm sbom --prefix packages/clients/typescript --omit=dev" in body
    assert "npm sbom --prefix packages/apps/devtools --omit=dev" in body
    assert "npm sbom --prefix packages/apps/vscode --omit=dev" in body
    assert "npm sbom --prefix examples/minimal_app/frontend --omit=dev" in body
    assert "tools/check_dependency_licenses.py" in body
    assert ".github/dependency-license-overrides.json" in body
    assert ".github/dependency-license-copyleft-exceptions.json" in body

    ci_doc = (root / "docs/developer/03-operations/01-ci.md").read_text(encoding="utf-8")
    assert (
        "uv export --locked --all-extras --no-hashes --format requirements-txt --output-file build/requirements-audit.txt"
        in ci_doc
    )
    assert (
        "pip-audit -r build/requirements-audit.txt --skip-editable --no-deps --disable-pip"
        in ci_doc
    )
    assert "npm ls --depth=0 --prefix packages/clients/typescript" in ci_doc
    assert "npm ls --depth=0 --prefix packages/apps/devtools" in ci_doc
    assert "npm ls --depth=0 --prefix packages/apps/vscode" in ci_doc
    assert "npm ls --depth=0 --prefix examples/minimal_app/frontend" in ci_doc
    assert "UV_PROJECT_ENVIRONMENT=build/sbom-venv uv sync --locked" in ci_doc
    assert "cyclonedx-py environment build/sbom-venv/bin/python" in ci_doc
    assert "npm sbom --prefix packages/apps/vscode --omit=dev" in ci_doc
    assert "npm sbom --prefix examples/minimal_app/frontend --omit=dev" in ci_doc
    assert ".github/dependency-license-overrides.json" in ci_doc
    assert ".github/dependency-license-copyleft-exceptions.json" in ci_doc
