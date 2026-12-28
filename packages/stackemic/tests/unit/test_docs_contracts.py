from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from .docsdoc_target import WEBSITE_CHANGELOG_OUTPUT_PATH, approved_website_output_path

ROOT = Path(__file__).resolve().parents[4]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_canonical_docs_reference_runtime_origin_contract() -> None:
    canonical_docs = [
        "README.md",
        "docs/README.md",
        "docs/user/09-operate/06-bootstrap.md",
        "docs/user/09-operate/03-production.md",
        "docs/developer/03-operations/02-releasing.md",
    ]
    merged = "\n".join(_read(path) for path in canonical_docs)
    assert "project_root" in merged
    assert "runtime_origin" in merged
    assert "project_key" in merged


def test_canonical_docs_do_not_reference_removed_devtools_fallbacks() -> None:
    canonical_docs = [
        "README.md",
        "docs/README.md",
        "docs/user/09-operate/03-production.md",
        "docs/user/09-operate/06-bootstrap.md",
        "packages/apps/devtools/README.md",
    ]
    merged = "\n".join(_read(path) for path in canonical_docs)
    assert "raw loopback `uvicorn` launches are also discoverable" not in merged
    assert "_infer_project_root_from_callstack" not in merged
    assert "detect_process_loopback_origin" not in merged
    assert "process listener discovery" not in merged


def test_docs_do_not_reference_removed_python_vite_bridge() -> None:
    merged = "\n".join(
        (
            _read("docs/user/10-reference/16-plugin-contracts.md"),
            _read(
                "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/export/README.md"
            ),
            _read("packages/stackemic/src/stackemic/client/transport.py"),
        )
    )
    assert "vite_artifacts_bridge" not in merged
    assert "ViteArtifactsBridge" not in merged


def test_release_docs_do_not_reference_npm_token_publish() -> None:
    release_doc = _read("docs/developer/03-operations/02-releasing.md")
    lowered = release_doc.lower()
    assert "npm config set //registry.npmjs.org/:_authToken".lower() not in lowered
    assert "export npm_token" not in lowered
    assert "export node_auth_token" not in lowered
    assert "node_auth_token=" not in lowered
    assert "trusted publishing" in release_doc


def test_production_guide_uses_supported_runtime_and_schema_modes() -> None:
    guide = _read("docs/user/09-operate/03-production.md")

    assert "STACKEMIC_MODE=frozen" not in guide
    assert 'mode="prod"' in guide
    assert 'SchemaManagementConfig(mode="verify")' in guide
    assert "offline freeze artifact" in guide.lower()


def test_architecture_layout_uses_current_package_boundaries() -> None:
    layout = _read("docs/developer/01-architecture/01-overview.md")

    assert "packages/stackemic/src/stackemic" in layout
    assert "packages/adapters/*" in layout
    assert "from stackemic.storage import UploadFile" in layout


def test_endpoint_call_docs_use_current_context_and_session_contract() -> None:
    report_service = _read("docs/user/02-tutorial/07-shared-report-service.md")
    reporting_orbit = _read("docs/user/02-tutorial/08-reporting-orbit.md")

    assert "tasks = Task.get(self)" in report_service
    assert "formatter = self.ctx.reports" in report_service
    assert "formatter = self.ctx.orbits.reporting.formatter" in reporting_orbit
    assert 'ctx={"reports": ReportFormatter()}' in report_service
    assert 'Orbit("reporting", ctx={"formatter": ReportFormatter()})' in reporting_orbit


def test_endpoint_reference_docs_forward_request_context() -> None:
    endpoint_reference = _read("docs/user/04-basics/02-endpoints.md")

    assert "User.by_id(self, user_id=user_id)" in endpoint_reference
    assert "User.post(self, name=name)" in endpoint_reference
    assert '__route__ = "users-workflow"' in endpoint_reference


def test_coverage_documentation_matches_enforced_floors() -> None:
    contributing = _read("CONTRIBUTING.md")
    normalized_contributing = " ".join(contributing.split())
    coverage_source = _read("tools/check_coverage_floor.py")

    assert "OVERALL_STATEMENT_FLOOR = 80.0" in coverage_source
    assert "OVERALL_BRANCH_FLOOR = 65.0" in coverage_source
    assert "80% overall statement coverage" in normalized_contributing
    assert "65% overall branch coverage" in normalized_contributing


@pytest.mark.parametrize(
    "path",
    (
        "sites/stackemic/content/pages/en/docs/v{docs_version}",
        "/home/someone/Website/sites/stackemic/content/pages/en/docs/v{docs_version}",
        "~/Website/sites/stackemic/content/pages/en/docs/v{docs_version}",
        "../Website/sites/stackemic/content/pages/en/docs/v1",
    ),
)
def test_docsdoc_output_rejects_unapproved_paths(path: str) -> None:
    with pytest.raises(AssertionError):
        approved_website_output_path(path)


def test_docsdoc_output_contract_in_separate_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "trees" / "stackemic"
    config_path = checkout / ".docsdoc.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(_read(".docsdoc.json"), encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", checkout)

    test_docsdoc_outputs_are_local_or_the_approved_website_target()


def test_docsdoc_outputs_are_local_or_the_approved_website_target() -> None:
    config = json.loads(_read(".docsdoc.json"))

    docs_outputs = config["outputs"]["docs"]
    local_outputs = [out for out in docs_outputs if not out["path"].startswith("..")]
    website_outputs = [out for out in docs_outputs if out["path"].startswith("..")]

    # In-repo doc outputs stay repository-relative and resolve inside the repo.
    assert local_outputs
    for output in local_outputs:
        resolved = (ROOT / output["path"]).resolve()
        assert resolved == ROOT or ROOT in resolved.parents

    # Exactly two outputs outside the repository are approved: the Website docs and the
    # Website changelog. They must keep their publishing routing and frontmatter so
    # dispatched pages land with their route pattern and metadata intact.
    assert len(website_outputs) == 2
    website_output, changelog_output = website_outputs
    assert changelog_output["path"] == WEBSITE_CHANGELOG_OUTPUT_PATH
    assert changelog_output["lanes"] == ["changelog"]
    assert changelog_output["frontmatter"]["fields"]["type"] == "changelog"
    assert changelog_output["publication"]["delivery"] == website_output["publication"]["delivery"]
    approved_website_output_path(website_output["path"])
    assert website_output["format"] == "mdx"
    assert website_output["mdx_components"] is True
    assert website_output["lanes"] == ["user_facing", "developer_facing"]
    assert website_output["route"]["base_prefix"] is None
    assert website_output["route"]["directory"] == "{lane.website_prefix}{template_lane_parent}"
    assert website_output["route"]["filename"] == "{template_name}.{ext}"
    assert website_output["frontmatter"]["enabled"] is True
    assert website_output["frontmatter"]["fields"]["docsVersion"] == "v{docs_version}"
    assert website_output["frontmatter"]["fields"]["status"] == "published"
    # Translation identities are unique per locale across every docs version on the Website.
    assert (
        website_output["frontmatter"]["fields"]["translationId"]
        == "{lane.translation_id}-v{docs_version}"
    )
    # A dispatch from a clean main checkout commits the Website docs and pushes Website main.
    assert website_output["publication"]["delivery"] == {
        "branch": "main",
        "remote": "origin",
        "source_branch": "main",
    }
    # One docs version per breaking release: the minor on 0.x, the major from 1.0.
    assert config["workflow"]["docs_version"] == {
        "source": "version.txt",
        "pattern": "^(?P<version>0\\.\\d+|[1-9]\\d*)",
    }


def test_docsdoc_docs_match_runtime_mode_and_endpoint_context_contracts() -> None:
    templates = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / ".docsdoc/templates").rglob("*.mdx")
    )

    assert 'mode="auto" resolves to `dev`' not in templates
    assert 'mode="auto"` normally resolves to `dev`' not in templates
    assert "default `auto` mode resolves to `dev`" not in templates
    assert "Do not pass `self` positionally" not in templates
    assert "do not pass `self` positionally" not in templates
    assert "called by positional self forwarding" not in templates
    assert "OtherModel.method(...)" not in templates
    assert "automatic context binding instead of manually forwarding `self`" not in templates
    assert 'plain local development, `mode="auto"` resolves to dev mode' not in _read(
        "packages/apps/devtools/README.md"
    )
