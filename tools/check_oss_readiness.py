from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path, PureWindowsPath
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]

PUBLIC_DOCS = [
    Path("README.md"),
    Path("CONTRIBUTING.md"),
    Path("docs/README.md"),
    Path("docs/user/01-start/01-install.md"),
    Path("docs/user/09-operate/01-testing.md"),
    Path("docs/developer/03-operations/01-ci.md"),
    Path("docs/developer/03-operations/02-releasing.md"),
    Path("packages/apps/devtools/README.md"),
]

REQUIRED_OSS_FILES = [
    Path("LICENSE"),
    Path("README.md"),
    Path("CONTRIBUTING.md"),
    Path("CODE_OF_CONDUCT.md"),
    Path("SECURITY.md"),
    Path("CHANGELOG.md"),
    Path("CONTRIBUTORS.md"),
    Path(".github/ISSUE_TEMPLATE/bug_report.md"),
    Path(".github/ISSUE_TEMPLATE/feature_request.md"),
    Path(".github/ISSUE_TEMPLATE/config.yml"),
    Path(".github/PULL_REQUEST_TEMPLATE.md"),
    Path(".github/dependency-license-allowlist.txt"),
    Path(".github/dependency-license-overrides.json"),
    Path(".github/dependency-license-copyleft-exceptions.json"),
]

JS_PACKAGES = [
    Path("packages/clients/typescript"),
    Path("packages/adapters/webmcp/client/typescript"),
    Path("packages/clients/plugins/tanstack"),
    Path("packages/apps/devtools"),
    Path("packages/apps/vscode"),
    Path("examples/minimal_app/frontend"),
]

ISSUE_TEMPLATE_CONFIG = Path(".github/ISSUE_TEMPLATE/config.yml")
DEPENDENCY_GOVERNANCE_WORKFLOW = Path(".github/workflows/dependency-governance.yml")
SECURITY_ADVISORY_URL = "https://github.com/LunisticAi/Stackemic/security/advisories/new"
NODE_ENGINE = ">=24.18 <25"
NPM_ENGINE = ">=11.5.1 <12"
JS_SBOM_OUTPUTS = {
    Path("packages/clients/typescript"): "sbom-typescript.json",
    Path("packages/apps/devtools"): "sbom-devtools.json",
    Path("packages/apps/vscode"): "sbom-vscode.json",
    Path("examples/minimal_app/frontend"): "sbom-minimal-frontend.json",
}
PYTHON_SBOM_SYNC_COMMAND = (
    "UV_PROJECT_ENVIRONMENT=build/sbom-venv uv sync --locked --all-packages "
    "--extra all --extra redis --no-dev"
)
PYTHON_SBOM_COMMAND = (
    "cyclonedx-py environment build/sbom-venv/bin/python "
    "--output-reproducible --output-file sbom-python.json"
)
LICENSE_POLICY_COMMAND = (
    "python tools/check_dependency_licenses.py "
    ".github/dependency-license-allowlist.txt "
    ".github/dependency-license-overrides.json "
    ".github/dependency-license-copyleft-exceptions.json "
    "sbom-python.json sbom-typescript.json sbom-devtools.json sbom-vscode.json "
    "sbom-minimal-frontend.json"
)

STALE_DOC_PATTERNS = [
    re.compile(r"(?<!packages/)stackemic/(?:tests|src)(?:/|\b)"),
    re.compile(r"(?<![\w/])(?:black|isort)\s+src(?:/|\b)"),
]


def _read_text(path: Path) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _check_markdown_fences(path: Path, text: str) -> list[str]:
    open_character: str | None = None
    open_length = 0
    for line in text.splitlines():
        indentation = len(line) - len(line.lstrip(" "))
        if indentation > 3:
            continue
        candidate = line[indentation:]
        match = re.match(r"(?P<fence>`{3,}|~{3,})(?P<suffix>.*)$", candidate)
        if match is None:
            continue
        fence = match.group("fence")
        suffix = match.group("suffix")
        if open_character is None:
            open_character = fence[0]
            open_length = len(fence)
            continue
        if fence[0] == open_character and len(fence) >= open_length and not suffix.strip():
            open_character = None
            open_length = 0
    if open_character is not None:
        return [f"{path}: unbalanced Markdown code fences"]
    return []


def check_docs() -> list[str]:
    failures: list[str] = []
    for path in PUBLIC_DOCS:
        full_path = ROOT / path
        if not full_path.exists():
            failures.append(f"missing public doc: {path}")
            continue
        text = _read_text(path)
        failures.extend(_check_markdown_fences(path, text))
        if any(pattern.search(text) for pattern in STALE_DOC_PATTERNS):
            failures.append(f"{path}: stale repository layout reference")
    return failures


def _load_json(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((ROOT / path).read_text(encoding="utf-8")))


def _is_external_file_dependency(package_root: Path, value: str) -> bool:
    if value.startswith("file:"):
        relative_value = value.removeprefix("file:")
    elif (
        value.startswith(("./", "../", "/", "~"))
        or Path(value).is_absolute()
        or PureWindowsPath(value).is_absolute()
    ):
        relative_value = value
    else:
        return False
    dependency_path = Path(relative_value)
    if (
        dependency_path.is_absolute()
        or PureWindowsPath(relative_value).is_absolute()
        or relative_value.startswith("~")
        or "\\" in relative_value
    ):
        return True
    target = (ROOT / package_root / dependency_path).resolve()
    try:
        target.relative_to(ROOT.resolve())
    except ValueError:
        return True
    return False


def check_js_manifests() -> list[str]:
    failures: list[str] = []
    for package_root in JS_PACKAGES:
        package_json = _load_json(package_root / "package.json")
        lock_path = package_root / "package-lock.json"
        if not (ROOT / lock_path).exists():
            failures.append(f"{package_root}: missing package-lock.json")
            continue
        lock_json = _load_json(lock_path)
        lockfile_version = lock_json.get("lockfileVersion")
        if (
            not isinstance(lockfile_version, int)
            or isinstance(lockfile_version, bool)
            or lockfile_version < 2
        ):
            failures.append(
                f"{package_root}: package-lock.json must use lockfileVersion 2 or newer"
            )
            continue
        lock_packages = lock_json.get("packages")
        if not isinstance(lock_packages, dict):
            failures.append(f"{package_root}: package-lock.json must contain a packages map")
            continue
        lock_root = lock_packages.get("", {})
        for key in ("name", "version"):
            if lock_root.get(key) != package_json.get(key):
                failures.append(f"{package_root}: lock root {key} does not match package.json")
        node_engine = (package_json.get("engines") or {}).get("node")
        if node_engine != NODE_ENGINE:
            failures.append(f"{package_root}: engines.node must be {NODE_ENGINE}")
        npm_engine = (package_json.get("engines") or {}).get("npm")
        if npm_engine != NPM_ENGINE:
            failures.append(f"{package_root}: engines.npm must be {NPM_ENGINE}")
        if lock_root.get("engines") != package_json.get("engines"):
            failures.append(f"{package_root}: lock root engines do not match package.json")
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            manifest_dependencies = package_json.get(section) or {}
            lock_dependencies = lock_root.get(section) or {}
            if lock_dependencies != manifest_dependencies:
                failures.append(f"{package_root}: lock root {section} do not match package.json")
            for name, value in manifest_dependencies.items():
                if _is_external_file_dependency(package_root, str(value)):
                    failures.append(f"{package_root}: {name} uses an unsafe local path: {value}")
        for entry_name, entry in lock_packages.items():
            if not isinstance(entry, dict):
                continue
            resolved = entry.get("resolved")
            local_reference = (
                resolved
                if resolved is not None
                else entry_name
                if entry.get("link") is True
                else None
            )
            if local_reference is not None and _is_external_file_dependency(
                package_root, str(local_reference)
            ):
                failures.append(
                    f"{package_root}: lock entry {entry_name} uses an unsafe local path: "
                    f"{local_reference}"
                )
    return failures


def check_required_files() -> list[str]:
    return [
        f"missing or empty OSS file: {path}"
        for path in REQUIRED_OSS_FILES
        if not (ROOT / path).is_file() or not (ROOT / path).read_text(encoding="utf-8").strip()
    ]


def check_issue_routing() -> list[str]:
    path = ROOT / ISSUE_TEMPLATE_CONFIG
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    failures: list[str] = []
    if "blank_issues_enabled: false" not in text:
        failures.append(f"{ISSUE_TEMPLATE_CONFIG}: blank public issues must be disabled")
    if SECURITY_ADVISORY_URL not in text:
        failures.append(f"{ISSUE_TEMPLATE_CONFIG}: missing private security advisory route")
    return failures


def check_dependency_governance() -> list[str]:
    path = ROOT / DEPENDENCY_GOVERNANCE_WORKFLOW
    if not path.is_file():
        return [f"missing dependency governance workflow: {DEPENDENCY_GOVERNANCE_WORKFLOW}"]
    commands = {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(
            (
                "UV_PROJECT_ENVIRONMENT=",
                "cyclonedx-py ",
                "npm sbom",
                "python tools/check_dependency_licenses.py ",
            )
        )
    }
    failures: list[str] = []
    if PYTHON_SBOM_SYNC_COMMAND not in commands:
        failures.append(
            f"{DEPENDENCY_GOVERNANCE_WORKFLOW}: missing locked runtime Python "
            "SBOM environment command"
        )
    if PYTHON_SBOM_COMMAND not in commands:
        failures.append(
            f"{DEPENDENCY_GOVERNANCE_WORKFLOW}: missing reproducible Python "
            "environment SBOM command"
        )
    for package_root, output in JS_SBOM_OUTPUTS.items():
        expected = f"npm sbom --prefix {package_root} --omit=dev --sbom-format=spdx > {output}"
        if expected not in commands:
            failures.append(
                f"{DEPENDENCY_GOVERNANCE_WORKFLOW}: missing npm 11 SPDX SBOM "
                f"runtime command for {package_root}"
            )
    if LICENSE_POLICY_COMMAND not in commands:
        failures.append(
            f"{DEPENDENCY_GOVERNANCE_WORKFLOW}: missing dependency license policy command"
        )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate open-source readiness guardrails.")
    parser.add_argument("--docs-only", action="store_true", help="Only validate public docs.")
    args = parser.parse_args()

    failures = check_docs()
    if not args.docs_only:
        failures.extend(check_required_files())
        failures.extend(check_issue_routing())
        failures.extend(check_dependency_governance())
        failures.extend(check_js_manifests())
    if failures:
        for failure in failures:
            print(failure, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
