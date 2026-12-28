from __future__ import annotations

import importlib.util
import json
from pathlib import Path


def _write_coverage_xml(
    path: Path,
    *,
    overall: float,
    overall_branch: float,
    files: dict[str, tuple[float, float]],
) -> None:
    package_lines = "\n".join(
        (
            "        "
            f'<class name="{name}" filename="{name}" line-rate="{rates[0]:.2f}" '
            f'branch-rate="{rates[1]:.2f}">'
            "<methods/>"
            "<lines/>"
            "</class>"
        )
        for name, rates in files.items()
    )
    path.write_text(
        f"""<?xml version="1.0" ?>
<coverage version="7.0" line-rate="{overall:.2f}" branch-rate="{overall_branch:.2f}" lines-valid="100" branches-valid="100">
  <packages>
    <package name="stackemic" line-rate="{overall:.2f}" branch-rate="0">
      <classes>
{package_lines}
      </classes>
    </package>
  </packages>
</coverage>
""",
        encoding="utf-8",
    )


def _write_coverage_json(path: Path, *, files: dict[str, tuple[int, int, int, int]]) -> None:
    covered_lines = sum(covered for covered, _total, _branches, _total_branches in files.values())
    total_lines = sum(total for _covered, total, _branches, _total_branches in files.values())
    covered_branches = sum(
        branches for _covered, _total, branches, _total_branches in files.values()
    )
    total_branches = sum(total for _covered, _total, _branches, total in files.values())
    payload = {
        "meta": {"format": 3, "branch_coverage": True},
        "files": {
            name: {
                "summary": {
                    "covered_lines": covered,
                    "num_statements": total,
                    "covered_branches": branches,
                    "num_branches": total_branches,
                }
            }
            for name, (covered, total, branches, total_branches) in files.items()
        },
        "totals": {
            "covered_lines": covered_lines,
            "num_statements": total_lines,
            "covered_branches": covered_branches,
            "num_branches": total_branches,
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _load_module(root: Path):
    module_path = root / "tools" / "check_coverage_floor.py"
    spec = importlib.util.spec_from_file_location("check_coverage_floor", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _passing_xml_files() -> dict[str, tuple[float, float]]:
    return {path: (0.92, 0.82) for path in _published_source_paths()}


def _passing_json_files() -> dict[str, tuple[int, int, int, int]]:
    return {path: (92, 100, 82, 100) for path in _published_source_paths()}


def _published_source_paths() -> tuple[str, ...]:
    return (
        "packages/stackemic/src/stackemic/runtime/health.py",
        "packages/stackemic/src/stackemic/core/execution/pipeline.py",
        "packages/stackemic/src/stackemic/core/execution/context.py",
        "packages/stackemic/src/stackemic/core/execution/dispatch.py",
        "packages/stackemic/src/stackemic/core/execution/telemetry.py",
        "packages/stackemic/src/stackemic/core/execution/policy_lifecycle.py",
        "packages/stackemic/src/stackemic/core/execution/policies/auth.py",
        "packages/stackemic/src/stackemic/core/execution/policies/contracts.py",
        "packages/stackemic/src/stackemic/core/execution/policies/engine.py",
        "packages/stackemic/src/stackemic/core/execution/policies/events.py",
        "packages/stackemic/src/stackemic/core/execution/policies/normalize.py",
        "packages/stackemic/src/stackemic/core/execution/policies/rate_limit.py",
        "packages/stackemic/src/stackemic/core/execution/policies/validation.py",
        "packages/stackemic/src/stackemic/tooling/commands/validate.py",
        "packages/stackemic/src/stackemic/storage/backends/memory.py",
        "packages/adapters/starlette/src/routes.py",
        "packages/adapters/fastapi/src/router.py",
        "packages/adapters/cli/src/request.py",
        "packages/adapters/fastmcp/src/tools.py",
        "packages/adapters/swagger/src/adapter.py",
        "packages/adapters/webmcp/src/projection.py",
        "packages/plugins/auth/src/runtime.py",
        "packages/plugins/audit/src/plugin.py",
        "packages/plugins/caching/src/keys.py",
        "packages/plugins/events/src/plugin.py",
        "packages/plugins/idempotency/src/plugin.py",
        "packages/plugins/push/src/api.py",
        "packages/push-relay/src/app.py",
        "packages/plugins/logging/src/plugin.py",
        "packages/plugins/middleware/src/plugin.py",
        "packages/plugins/ratelimit/src/plugin.py",
        "packages/plugins/soft_delete/src/plugin.py",
        "packages/plugins/telemetry/src/instrumentor.py",
        "packages/plugins/timestamps/src/plugin.py",
        "packages/orbits/commands/src/orbit.py",
        "packages/orbits/files/src/orbit.py",
        "packages/orbits/git/src/orbit.py",
        "packages/orbits/projects/src/orbit.py",
        "packages/adapters/lancedb/src/backend.py",
        "packages/adapters/sqlite_vectors/src/backend.py",
        "packages/adapters/iroh/src/transport.py",
        "packages/tooling/language-server/src/stackemic_lsp/server.py",
        "packages/tooling/mcp-server/src/stackemic_mcp/server.py",
    )


def test_coverage_inventory_matches_workspace_members() -> None:
    root = Path(__file__).resolve().parents[4]
    module = _load_module(root)

    assert module._inventory_failures() == []


def test_check_coverage_floor_accepts_repo_thresholds(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    coverage_xml = tmp_path / "coverage.xml"
    _write_coverage_xml(
        coverage_xml,
        overall=0.91,
        overall_branch=0.81,
        files=_passing_xml_files(),
    )

    module = _load_module(root)

    assert module.main([str(coverage_xml)]) == 0


def test_check_coverage_floor_rejects_subtree_below_floor(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    coverage_xml = tmp_path / "coverage.xml"
    files = _passing_xml_files()
    files["packages/adapters/starlette/src/routes.py"] = (
        0.84,
        0.82,
    )
    _write_coverage_xml(coverage_xml, overall=0.90, overall_branch=0.80, files=files)

    module = _load_module(root)

    assert module.main([str(coverage_xml)]) == 1


def test_check_coverage_floor_accepts_unambiguous_json_paths(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    coverage_json = tmp_path / "coverage.json"
    _write_coverage_json(coverage_json, files=_passing_json_files())

    module = _load_module(root)

    assert module.main([str(coverage_json)]) == 0


def test_check_coverage_floor_rejects_distribution_branch_floor(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    coverage_json = tmp_path / "coverage.json"
    files = _passing_json_files()
    files["packages/adapters/fastapi/src/router.py"] = (
        90,
        100,
        59,
        100,
    )
    _write_coverage_json(coverage_json, files=files)

    module = _load_module(root)

    assert module.main([str(coverage_json)]) == 1


def test_check_coverage_floor_rejects_report_without_branch_measurement(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    coverage_json = tmp_path / "coverage.json"
    _write_coverage_json(coverage_json, files=_passing_json_files())
    payload = json.loads(coverage_json.read_text(encoding="utf-8"))
    payload["meta"]["branch_coverage"] = False
    coverage_json.write_text(json.dumps(payload), encoding="utf-8")

    module = _load_module(root)

    assert module.main([str(coverage_json)]) == 1


def test_xml_branch_aggregation_uses_branch_totals() -> None:
    root = Path(__file__).resolve().parents[4]
    module = _load_module(root)
    large = module._class_metrics(
        module.ET.fromstring(
            '<class line-rate="1" branch-rate="0.5"><lines>'
            '<line number="1" hits="1" branch="true" condition-coverage="50% (50/100)"/>'
            "</lines></class>"
        )
    )
    small = module._class_metrics(
        module.ET.fromstring(
            '<class line-rate="1" branch-rate="1"><lines>'
            '<line number="1" hits="1" branch="true" condition-coverage="100% (10/10)"/>'
            "</lines></class>"
        )
    )

    actual = module._aggregate([("large.py", large), ("small.py", small)], branch=True)
    assert abs(actual - (60 / 110 * 100)) < 1e-9
