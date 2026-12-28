from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _fail(code: str, message: str) -> int:
    print(json.dumps({"code": code, "message": message}), file=sys.stderr)
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate benchmark execution against baseline.")
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    if baseline.get("format_version") != 1:
        return _fail("benchmark_baseline_invalid", "Benchmark baseline format is unsupported.")
    root = ET.parse(args.junit).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not suites and root.tag == "testsuites":
        suites = [root]
    tests = sum(int(suite.attrib.get("tests", "0")) for suite in suites)
    failures = sum(int(suite.attrib.get("failures", "0")) for suite in suites)
    errors = sum(int(suite.attrib.get("errors", "0")) for suite in suites)
    skipped = sum(int(suite.attrib.get("skipped", "0")) for suite in suites)
    duration = sum(float(suite.attrib.get("time", "0")) for suite in suites)
    executed = tests - skipped
    if executed <= 0:
        return _fail("benchmark_zero_execution", "Benchmark workflow executed zero tests.")
    minimum = int(baseline.get("minimum_executed_tests", 1))
    if executed < minimum:
        return _fail(
            "benchmark_execution_below_baseline",
            f"Executed {executed} benchmarks; reviewed baseline requires at least {minimum}.",
        )
    maximum_seconds = baseline.get("maximum_total_seconds")
    if maximum_seconds is not None and duration > float(maximum_seconds):
        return _fail(
            "benchmark_duration_regression",
            f"Benchmark duration {duration:.3f}s exceeds baseline {maximum_seconds}s.",
        )
    if failures or errors:
        return _fail(
            "benchmark_failures",
            f"Benchmark results contain {failures} failures and {errors} errors.",
        )
    summary = {
        "baseline": baseline,
        "duration_seconds": duration,
        "errors": errors,
        "executed_tests": executed,
        "failures": failures,
        "format_version": 1,
        "skipped_tests": skipped,
        "total_tests": tests,
    }
    args.output.write_text(
        json.dumps(summary, allow_nan=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
