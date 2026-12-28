"""Doctor command handlers."""

from __future__ import annotations

from typing import Any, List

from stackemic.packaging.distributions import (
    format_distribution_report,
    inspect_installed_distributions,
)


def _print_environment_checks(*, verbose: bool, summarize: bool = True) -> List[str]:
    issues: List[str] = []
    checks_passed = 0

    print("Stackemic Doctor")
    print("=" * 40)
    print("")

    try:
        from stackemic import __version__ as version

        print(f"[OK] Stackemic installed (version: {version})")
        checks_passed += 1
    except ImportError:
        issues.append("Stackemic is not installed")
        print("[FAIL] Stackemic not installed")

    try:
        import sqlalchemy

        sa_version = getattr(sqlalchemy, "__version__", "unknown")
        print(f"[OK] SQLAlchemy installed (version: {sa_version})")
        checks_passed += 1
    except ImportError:
        issues.append("SQLAlchemy is not installed (required)")
        print("[FAIL] SQLAlchemy not installed")

    if summarize:
        print("")
        print("=" * 40)
        print(f"Checks passed: {checks_passed}")
        if issues:
            print(f"Issues found: {len(issues)}")
            for issue in issues:
                print(f"  - {issue}")
        else:
            print("All checks passed!")
    if verbose:
        print("")
    return issues


def handle_doctor(args: Any) -> int:
    verbose = bool(getattr(args, "verbose", False))
    distributions = bool(getattr(args, "distributions", False))
    issues = _print_environment_checks(
        verbose=verbose,
        summarize=not distributions,
    )
    if distributions:
        report = inspect_installed_distributions()
        print("")
        for line in format_distribution_report(report):
            print(line)
        issues.extend(report.diagnostics)
        print("")
        print("=" * 40)
        if issues:
            print(f"Issues found: {len(issues)}")
            for issue in issues:
                print(f"  - {issue}")
        else:
            print("All checks passed!")
    return 1 if issues else 0
