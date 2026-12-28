"""Validate the immutable npm release surface reported by ``npm pack``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterable

ALLOWED_ROOT_FILES = {"LICENSE", "README.md", "package.json"}
# The build folders that each package publishes, next to its README.md and LICENSE.
RELEASE_FOLDERS = {
    "@lunisticai/stackemic": {"dist", "wasm"},
    "@lunisticai/stackemic-webmcp": {"dist"},
    "@lunisticai/stackemic-tanstack": {"dist"},
    "@lunisticai/stackemic-devtools": {"dist"},
}
RELEASE_BINS = {
    "@lunisticai/stackemic": {"stackemic-client": "./dist/cli.js"},
    "@lunisticai/stackemic-webmcp": None,
    "@lunisticai/stackemic-tanstack": None,
    "@lunisticai/stackemic-devtools": {"stackemic-devtools": "./dist/server/cli.js"},
}


def _declared_paths(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        if value.startswith("./"):
            yield value.removeprefix("./")
        return
    if isinstance(value, dict):
        for nested in value.values():
            yield from _declared_paths(nested)


def _write_report(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def check_package_release_contract(package: dict[str, Any], expected_name: str) -> list[str]:
    """Check metadata required for a public, executable npm release."""
    errors: list[str] = []
    if package.get("name") != expected_name:
        errors.append(f"package name must be {expected_name}")
    if package.get("private") is True:
        errors.append(f"{expected_name}: package must not be private")
    if package.get("license") != "MPL-2.0":
        errors.append(f"{expected_name}: license must be MPL-2.0")
    publish_config = package.get("publishConfig") or {}
    if not isinstance(publish_config, dict) or publish_config.get("access") != "public":
        errors.append(f"{expected_name}: publishConfig.access must be public")
    files = package.get("files")
    release_files = {*RELEASE_FOLDERS.get(expected_name, {"dist"}), "README.md", "LICENSE"}
    if not isinstance(files, list) or set(files) != release_files:
        expected_files = ", ".join(sorted(release_files))
        errors.append(f"{expected_name}: files must contain exactly {expected_files}")
    bins = package.get("bin")
    expected_bins = RELEASE_BINS.get(expected_name)
    if expected_name not in RELEASE_BINS:
        errors.append(f"{expected_name}: package has no release contract")
    elif expected_bins is None:
        if bins is not None:
            errors.append(f"{expected_name}: package must not declare a bin")
    elif not isinstance(bins, dict) or bins != expected_bins:
        errors.append(
            f"{expected_name}: package.bin does not match the release executable contract"
        )
    else:
        for name, value in bins.items():
            if not isinstance(value, str) or not value.startswith("./dist/"):
                errors.append(f"{expected_name}: bin.{name} must point inside ./dist/")
    for section in ("dependencies", "optionalDependencies"):
        dependencies = package.get(section) or {}
        if isinstance(dependencies, dict):
            for name, value in dependencies.items():
                text = str(value)
                if text.startswith(("file:", "link:", "workspace:", "./", "../", "/")):
                    errors.append(f"{expected_name}: {section}.{name} must not use a local path")
    return errors


def check_pack_manifest(
    manifest_path: Path,
    package_json_path: Path,
    *,
    report_path: Path | None = None,
    require_release_contract: bool = False,
) -> dict[str, object]:
    manifest_text = manifest_path.read_text(encoding="utf-8")
    try:
        manifest = json.loads(manifest_text)
    except json.JSONDecodeError as exc:
        marker = manifest_text.rfind("\n[")
        if marker < 0:
            raise RuntimeError("npm pack manifest is not valid JSON") from exc
        try:
            manifest = json.loads(manifest_text[marker + 1 :])
        except json.JSONDecodeError as nested_exc:
            raise RuntimeError("npm pack manifest is not valid JSON") from nested_exc
    package = json.loads(package_json_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, list) or len(manifest) != 1:
        raise RuntimeError("npm pack manifest must describe exactly one package")
    packed = manifest[0]
    if packed.get("name") != package.get("name"):
        raise RuntimeError("npm pack manifest package name mismatch")
    if packed.get("version") != package.get("version"):
        raise RuntimeError("npm pack manifest package version mismatch")

    file_entries = packed.get("files")
    if not isinstance(file_entries, list):
        raise RuntimeError("npm pack manifest files must be a list")
    files = sorted(
        {
            str(entry.get("path", "")).removeprefix("package/")
            for entry in file_entries
            if isinstance(entry, dict) and str(entry.get("path", "")).strip()
        }
    )
    folders = tuple(
        f"{folder}/" for folder in RELEASE_FOLDERS.get(str(package.get("name")), {"dist"})
    )
    unexpected = sorted(
        path for path in files if path not in ALLOWED_ROOT_FILES and not path.startswith(folders)
    )
    if unexpected:
        raise RuntimeError("npm package contains unexpected files: " + ", ".join(unexpected))

    required = set(_declared_paths(package.get("exports") or {}))
    required.update(_declared_paths(package.get("bin") or {}))
    missing = sorted(required - set(files))
    if missing:
        raise RuntimeError("npm package is missing declared release files: " + ", ".join(missing))
    if require_release_contract:
        errors = check_package_release_contract(package, str(package.get("name", "")))
        if errors:
            raise RuntimeError("npm release contract failed: " + "; ".join(errors))

    report: dict[str, object] = {
        "schema_version": 1,
        "name": str(package["name"]),
        "version": str(package["version"]),
        "file_count": len(files),
        "files": files,
        "required_entries": sorted(required),
    }
    if report_path is not None:
        _write_report(report_path, report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--package-json", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--require-release-contract", action="store_true")
    args = parser.parse_args()
    check_pack_manifest(
        args.manifest,
        args.package_json,
        report_path=args.report,
        require_release_contract=args.require_release_contract,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
