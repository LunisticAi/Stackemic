#!/usr/bin/env python3
from __future__ import annotations

import fnmatch
import json
import re
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable, NamedTuple, Sequence

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOTS = (
    "packages/stackemic/src/stackemic",
    "packages/adapters/starlette/src",
    "packages/adapters/fastapi/src",
    "packages/adapters/cli/src",
    "packages/adapters/fastmcp/src",
    "packages/adapters/swagger/src",
    "packages/plugins/audit/src",
    "packages/plugins/auth/src",
    "packages/plugins/caching/src",
    "packages/plugins/events/src",
    "packages/plugins/idempotency/src",
    "packages/plugins/push/src",
    "packages/push-relay/src",
    "packages/plugins/logging/src",
    "packages/plugins/middleware/src",
    "packages/plugins/ratelimit/src",
    "packages/plugins/soft_delete/src",
    "packages/plugins/telemetry/src",
    "packages/plugins/timestamps/src",
    "packages/orbits/commands/src",
    "packages/orbits/files/src",
    "packages/orbits/git/src",
    "packages/orbits/projects/src",
    "packages/adapters/lancedb/src",
    "packages/adapters/sqlite_vectors/src",
    "packages/adapters/iroh/src",
    "packages/adapters/webmcp/src",
    "packages/tooling/language-server/src/stackemic_lsp",
    "packages/tooling/mcp-server/src/stackemic_mcp",
)
OVERALL_STATEMENT_FLOOR = 80.0
OVERALL_BRANCH_FLOOR = 65.0
DISTRIBUTION_FLOORS: tuple[tuple[str, str, float, float], ...] = (
    ("stackemic-core", "packages/stackemic/src/stackemic/*", 80.0, 65.0),
    ("stackemic-audit", "packages/plugins/audit/src/*", 70.0, 55.0),
    (
        "stackemic-starlette",
        "packages/adapters/starlette/src/*",
        85.0,
        65.0,
    ),
    ("stackemic-fastapi", "packages/adapters/fastapi/src/*", 75.0, 60.0),
    ("stackemic-cli", "packages/adapters/cli/src/*", 75.0, 60.0),
    ("stackemic-fastmcp", "packages/adapters/fastmcp/src/*", 75.0, 60.0),
    ("stackemic-swagger", "packages/adapters/swagger/src/*", 70.0, 55.0),
    ("stackemic-auth", "packages/plugins/auth/src/*", 65.0, 35.0),
    ("stackemic-caching", "packages/plugins/caching/src/*", 70.0, 55.0),
    ("stackemic-events", "packages/plugins/events/src/*", 70.0, 55.0),
    (
        "stackemic-idempotency",
        "packages/plugins/idempotency/src/*",
        80.0,
        65.0,
    ),
    ("stackemic-push", "packages/plugins/push/src/*", 70.0, 55.0),
    ("stackemic-push-relay", "packages/push-relay/src/*", 70.0, 55.0),
    ("stackemic-logging", "packages/plugins/logging/src/*", 70.0, 55.0),
    ("stackemic-middleware", "packages/plugins/middleware/src/*", 70.0, 55.0),
    ("stackemic-ratelimit", "packages/plugins/ratelimit/src/*", 70.0, 55.0),
    ("stackemic-soft-delete", "packages/plugins/soft_delete/src/*", 70.0, 55.0),
    (
        "stackemic-telemetry",
        "packages/plugins/telemetry/src/*",
        68.0,
        40.0,
    ),
    ("stackemic-timestamps", "packages/plugins/timestamps/src/*", 70.0, 55.0),
    ("stackemic-commands", "packages/orbits/commands/src/*", 85.0, 70.0),
    ("stackemic-files", "packages/orbits/files/src/*", 85.0, 70.0),
    ("stackemic-git", "packages/orbits/git/src/*", 85.0, 70.0),
    ("stackemic-projects", "packages/orbits/projects/src/*", 85.0, 70.0),
    ("stackemic-lancedb", "packages/adapters/lancedb/src/*", 70.0, 55.0),
    ("stackemic-sqlite-vectors", "packages/adapters/sqlite_vectors/src/*", 85.0, 75.0),
    ("stackemic-iroh", "packages/adapters/iroh/src/*", 70.0, 55.0),
    ("stackemic-webmcp", "packages/adapters/webmcp/src/*", 70.0, 55.0),
    ("stackemic-lsp", "packages/tooling/language-server/src/stackemic_lsp/*", 65.0, 45.0),
    ("stackemic-mcp", "packages/tooling/mcp-server/src/stackemic_mcp/*", 75.0, 60.0),
)
PATH_FLOORS: tuple[tuple[str, float, float], ...] = (
    ("packages/stackemic/src/stackemic/runtime/*", 80.0, 65.0),
    ("packages/stackemic/src/stackemic/core/execution/pipeline.py", 90.0, 80.0),
    ("packages/stackemic/src/stackemic/core/execution/context.py", 90.0, 80.0),
    ("packages/stackemic/src/stackemic/core/execution/dispatch.py", 90.0, 80.0),
    ("packages/stackemic/src/stackemic/core/execution/telemetry.py", 90.0, 80.0),
    ("packages/stackemic/src/stackemic/core/execution/policy_lifecycle.py", 90.0, 80.0),
    ("packages/stackemic/src/stackemic/core/execution/policies/*.py", 75.0, 60.0),
    ("packages/stackemic/src/stackemic/storage/*", 75.0, 58.0),
    ("packages/stackemic/src/stackemic/tooling/commands/*", 55.0, 45.0),
)


def _inventory_failures() -> list[str]:
    root_config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    workspace_members = set(root_config["tool"]["uv"]["workspace"]["members"])
    metadata_only_members = {"packages/distributions/stackemic"}
    # Rust members have no Python source for coverage.py; cargo tests cover them.
    native_members = {"packages/adapters/fastmcp/relay"}
    covered_workspace_members = workspace_members - metadata_only_members - native_members
    source_members = {root.split("/src", 1)[0] for root in SOURCE_ROOTS}
    floor_members = {
        pattern.split("/src/", 1)[0]: name
        for name, pattern, _statement, _branch in DISTRIBUTION_FLOORS
    }
    failures: list[str] = []
    if source_members != covered_workspace_members:
        failures.append(
            "coverage sources do not match workspace members: "
            f"missing={sorted(covered_workspace_members - source_members)}, "
            f"extra={sorted(source_members - covered_workspace_members)}"
        )
    if set(floor_members) != covered_workspace_members:
        failures.append(
            "distribution floors do not match workspace members: "
            f"missing={sorted(covered_workspace_members - set(floor_members))}, "
            f"extra={sorted(set(floor_members) - covered_workspace_members)}"
        )
    for member, expected_name in floor_members.items():
        package_config = tomllib.loads(
            (ROOT / member / "pyproject.toml").read_text(encoding="utf-8")
        )
        actual_name = package_config["project"]["name"]
        if actual_name != expected_name:
            failures.append(
                f"coverage floor name {expected_name!r} does not match "
                f"{member} project name {actual_name!r}"
            )
    return failures


class CoverageMetrics(NamedTuple):
    statement_rate: float
    statements: int
    branch_rate: float
    branches: int
    branch_measured: bool


def _normalize_filename(raw: str) -> str:
    normalized = raw.replace("\\", "/").strip()
    if not normalized:
        return normalized
    if any(normalized.startswith(root) for root in SOURCE_ROOTS):
        return normalized

    candidate = Path(normalized)
    if candidate.is_absolute():
        try:
            return candidate.relative_to(ROOT).as_posix()
        except ValueError:
            return candidate.as_posix()

    trimmed = normalized.lstrip("./")
    if trimmed.startswith("src/stackemic/"):
        return f"packages/stackemic/{trimmed}"
    if trimmed.startswith("stackemic/src/stackemic/"):
        return f"packages/{trimmed}"
    if trimmed.startswith("packages/"):
        return trimmed
    if trimmed.startswith("packages/stackemic/src/stackemic/"):
        return trimmed
    return f"{SOURCE_ROOTS[0]}/{trimmed}"


def _class_metrics(node: ET.Element) -> CoverageMetrics:
    lines = node.findall("./lines/line")
    if lines:
        total = len(lines)
        covered = sum(1 for line in lines if int(line.attrib.get("hits", "0")) > 0)
        statement_rate = covered / total * 100.0 if total else 0.0
    else:
        total = 0
        statement_rate = float(node.attrib.get("line-rate", "0")) * 100.0
    covered_branches = 0
    total_branches = 0
    for line in lines:
        condition_coverage = line.attrib.get("condition-coverage", "")
        match = re.search(r"\((\d+)/(\d+)\)", condition_coverage)
        if match is not None:
            covered_branches += int(match.group(1))
            total_branches += int(match.group(2))
    return CoverageMetrics(
        statement_rate=statement_rate,
        statements=total,
        branch_rate=(
            covered_branches / total_branches * 100.0
            if total_branches
            else float(node.attrib.get("branch-rate", "1")) * 100.0
        ),
        branches=total_branches,
        branch_measured="branch-rate" in node.attrib,
    )


def _parse_file_coverage(path: Path) -> tuple[CoverageMetrics, dict[str, CoverageMetrics]]:
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        totals = payload.get("totals", {})
        total_lines = int(totals.get("num_statements", 0))
        covered_lines = int(totals.get("covered_lines", 0))
        branch_measured = bool(payload.get("meta", {}).get("branch_coverage", False))
        total_branches = int(totals.get("num_branches", 0))
        covered_branches = int(totals.get("covered_branches", 0))
        overall = CoverageMetrics(
            statement_rate=(covered_lines / total_lines * 100.0) if total_lines else 0.0,
            statements=total_lines,
            branch_rate=(covered_branches / total_branches * 100.0) if total_branches else 100.0,
            branches=total_branches,
            branch_measured=branch_measured,
        )
        json_files: dict[str, CoverageMetrics] = {}
        for raw_path, details in payload.get("files", {}).items():
            summary = details.get("summary", {})
            line_count = int(summary.get("num_statements", 0))
            covered = int(summary.get("covered_lines", 0))
            branch_count = int(summary.get("num_branches", 0))
            covered_branch_count = int(summary.get("covered_branches", 0))
            json_files[_normalize_filename(raw_path)] = CoverageMetrics(
                statement_rate=(covered / line_count * 100.0) if line_count else 0.0,
                statements=line_count,
                branch_rate=(
                    covered_branch_count / branch_count * 100.0 if branch_count else 100.0
                ),
                branches=branch_count,
                branch_measured=branch_measured,
            )
        return overall, json_files

    root = ET.parse(path).getroot()
    overall = CoverageMetrics(
        statement_rate=float(root.attrib.get("line-rate", "0")) * 100.0,
        statements=int(root.attrib.get("lines-valid", "0")),
        branch_rate=float(root.attrib.get("branch-rate", "1")) * 100.0,
        branches=int(root.attrib.get("branches-valid", "0")),
        branch_measured="branches-valid" in root.attrib,
    )
    xml_files: dict[str, CoverageMetrics] = {}
    for class_node in root.findall(".//class"):
        filename = _normalize_filename(class_node.attrib.get("filename", ""))
        if not filename:
            continue
        xml_files[filename] = _class_metrics(class_node)
    return overall, xml_files


def _aggregate(matches: Iterable[tuple[str, CoverageMetrics]], *, branch: bool) -> float:
    weighted_total = 0.0
    total_lines = 0
    fallback_rates: list[float] = []

    for _path, metrics in matches:
        rate = metrics.branch_rate if branch else metrics.statement_rate
        count = metrics.branches if branch else metrics.statements
        if count > 0:
            weighted_total += rate * count
            total_lines += count
        else:
            fallback_rates.append(rate)

    if total_lines > 0:
        return weighted_total / total_lines
    if fallback_rates:
        return sum(fallback_rates) / len(fallback_rates)
    raise ValueError("no matches")


def main(argv: Sequence[str] | None = None) -> int:
    args = list(argv or sys.argv[1:])
    inventory_failures = _inventory_failures()
    if inventory_failures:
        for failure in inventory_failures:
            print(f"coverage inventory failure: {failure}", file=sys.stderr)
        return 1
    if args == ["--print-pytest-args"]:
        print(" ".join(f"--cov={root}" for root in SOURCE_ROOTS))
        return 0
    coverage_path = Path(args[0] if args else "coverage.json")
    if not coverage_path.is_absolute():
        coverage_path = (Path.cwd() / coverage_path).resolve()

    if not coverage_path.exists():
        print(f"Coverage report not found: {coverage_path}", file=sys.stderr)
        return 1

    overall, files = _parse_file_coverage(coverage_path)
    failures: list[str] = []

    if overall.statement_rate < OVERALL_STATEMENT_FLOOR:
        failures.append(
            "overall statement coverage "
            f"{overall.statement_rate:.2f}% < {OVERALL_STATEMENT_FLOOR:.2f}%"
        )
    if not overall.branch_measured:
        failures.append("coverage report does not contain branch measurement data")
    elif overall.branch_rate < OVERALL_BRANCH_FLOOR:
        failures.append(
            f"overall branch coverage {overall.branch_rate:.2f}% < {OVERALL_BRANCH_FLOOR:.2f}%"
        )

    for name, pattern, statement_floor, branch_floor in DISTRIBUTION_FLOORS:
        matched = [(path, data) for path, data in files.items() if fnmatch.fnmatch(path, pattern)]
        if not matched:
            failures.append(f"no coverage entries matched distribution {name}: {pattern}")
            continue
        statement_actual = _aggregate(matched, branch=False)
        branch_actual = _aggregate(matched, branch=True)
        if statement_actual < statement_floor:
            failures.append(
                f"{name} statement coverage {statement_actual:.2f}% < {statement_floor:.2f}%"
            )
        if not all(metrics.branch_measured for _path, metrics in matched):
            failures.append(f"{name} does not contain branch measurement data")
        elif branch_actual < branch_floor:
            failures.append(f"{name} branch coverage {branch_actual:.2f}% < {branch_floor:.2f}%")

    for pattern, statement_floor, branch_floor in PATH_FLOORS:
        matched = [(path, data) for path, data in files.items() if fnmatch.fnmatch(path, pattern)]
        if not matched:
            failures.append(f"no coverage entries matched {pattern}")
            continue
        statement_actual = _aggregate(matched, branch=False)
        branch_actual = _aggregate(matched, branch=True)
        if statement_actual < statement_floor:
            failures.append(
                f"{pattern} statement coverage {statement_actual:.2f}% < {statement_floor:.2f}%"
            )
        if not all(metrics.branch_measured for _path, metrics in matched):
            failures.append(f"{pattern} does not contain branch measurement data")
        elif branch_actual < branch_floor:
            failures.append(f"{pattern} branch coverage {branch_actual:.2f}% < {branch_floor:.2f}%")

    if failures:
        for failure in failures:
            print(f"coverage floor failure: {failure}", file=sys.stderr)
        return 1

    print("Coverage floors satisfied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
