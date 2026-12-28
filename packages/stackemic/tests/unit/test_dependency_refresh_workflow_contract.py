from __future__ import annotations

from pathlib import Path

import yaml


def _load_workflow(path: Path) -> dict:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert isinstance(data, dict)
    return data


def test_dependency_refresh_workflow_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow = _load_workflow(root / ".github/workflows/dependency-refresh.yml")

    on_block = workflow.get("on") or workflow.get(True)
    assert isinstance(on_block, dict)
    assert "schedule" in on_block
    assert "workflow_dispatch" in on_block

    jobs = workflow["jobs"]
    refresh = jobs["refresh-lockfiles"]
    publish = jobs["open-refresh-pr"]
    steps = str(refresh["steps"])

    assert workflow["permissions"] == {"contents": "read"}
    assert refresh["permissions"] == {"contents": "read"}
    assert publish["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert publish["needs"] == "refresh-lockfiles"

    checkout = refresh["steps"][0]
    assert checkout["with"]["persist-credentials"] == "false"
    assert checkout["with"]["fetch-depth"] == "1"
    assert '"uv==0.8.13"' in steps
    assert "--upgrade pip uv" not in steps
    assert "Assert Git credentials are absent" in steps
    assert "http.https://github.com/.extraheader" in steps
    assert "uv lock --upgrade" in steps
    assert "--ignore-scripts" in steps
    assert "peter-evans/create-pull-request@" not in steps

    publish_steps = str(publish["steps"])
    assert "npm install" not in publish_steps
    assert "uv lock" not in publish_steps
    assert "Reject unexpected changed paths" in publish_steps
    assert "peter-evans/create-pull-request@" in publish_steps
    assert "secrets.DEPENDENCY_REFRESH_TOKEN" in publish_steps

    add_paths = publish_steps
    assert "uv.lock" in add_paths
    assert "packages/clients/typescript/package-lock.json" in add_paths
    assert "packages/apps/devtools/package-lock.json" in add_paths
    assert "packages/apps/vscode/package-lock.json" in add_paths
    assert "examples/minimal_app/frontend/package-lock.json" in add_paths
