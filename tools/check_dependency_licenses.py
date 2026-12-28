from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

EXPRESSION_TOKEN_RE = re.compile(r"[A-Za-z0-9.+-]+")
EXPRESSION_OPERATORS = {"AND", "OR", "WITH"}
IGNORED_LICENSE_VALUES = {"", "NOASSERTION", "NONE", "UNLICENSED"}
PYPI_LICENSE_CLASSIFIER_ALIASES = {
    "License :: OSI Approved :: Apache Software License": {"Apache-2.0"},
    "License :: OSI Approved :: BSD License": {"LicenseRef-PyPI-BSD"},
    "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": {"MPL-2.0"},
}
OVERRIDE_FIELDS = {"licenses", "evidence"}
COPYLEFT_EXCEPTION_FIELDS = {"licenses", "usage", "evidence"}
NON_DISTRIBUTED_TOOLING = "non-distributed-tooling"


def _load_allowlist(path: Path) -> set[str]:
    allowed: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        allowed.add(candidate)
    if not allowed:
        raise ValueError(f"Allowlist is empty: {path}")
    return allowed


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _load_overrides(path: Path) -> dict[str, set[str]]:
    raw = json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=_unique_json_object,
    )
    if not isinstance(raw, dict):
        raise ValueError(f"License overrides must be a JSON object: {path}")

    overrides: dict[str, set[str]] = {}
    for identity, value in raw.items():
        if not isinstance(identity, str):
            raise ValueError(f"License override keys must be strings: {path}")
        package, separator, version = identity.rpartition("@")
        if not separator or not package.startswith("pkg:") or "/" not in package or not version:
            raise ValueError(f"License override key must be an exact versioned purl: {identity}")
        if not isinstance(value, dict) or set(value) != OVERRIDE_FIELDS:
            raise ValueError(f"{identity}: override must contain exactly licenses and evidence")

        raw_licenses = value["licenses"]
        if not isinstance(raw_licenses, list) or not raw_licenses:
            raise ValueError(f"{identity}: override must contain a non-empty licenses list")
        licenses: set[str] = set()
        for raw_license in raw_licenses:
            if (
                not isinstance(raw_license, str)
                or not raw_license.strip()
                or EXPRESSION_TOKEN_RE.fullmatch(raw_license) is None
                or raw_license.upper() in EXPRESSION_OPERATORS
                or raw_license.upper() in IGNORED_LICENSE_VALUES
            ):
                raise ValueError(f"{identity}: override licenses must be individual identifiers")
            licenses.add(raw_license)
        if len(licenses) != len(raw_licenses):
            raise ValueError(f"{identity}: override licenses must be unique")

        evidence = value["evidence"]
        if not isinstance(evidence, str):
            raise ValueError(f"{identity}: override must use an HTTPS evidence URL")
        parsed_evidence = urlsplit(evidence)
        if parsed_evidence.scheme != "https" or not parsed_evidence.netloc:
            raise ValueError(f"{identity}: override must use an HTTPS evidence URL")
        overrides[identity] = licenses
    return overrides


def _load_copyleft_exceptions(path: Path) -> dict[str, set[str]]:
    raw = json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=_unique_json_object,
    )
    if not isinstance(raw, dict):
        raise ValueError(f"Copyleft exceptions must be a JSON object: {path}")

    exceptions: dict[str, set[str]] = {}
    for identity, value in raw.items():
        if not isinstance(identity, str):
            raise ValueError(f"Copyleft exception keys must be strings: {path}")
        package, separator, version = identity.rpartition("@")
        if not separator or not package.startswith("pkg:") or "/" not in package or not version:
            raise ValueError(f"Copyleft exception key must be an exact versioned purl: {identity}")
        if not isinstance(value, dict) or set(value) != COPYLEFT_EXCEPTION_FIELDS:
            raise ValueError(
                f"{identity}: copyleft exception must contain exactly licenses, usage, and evidence"
            )
        if value["usage"] != NON_DISTRIBUTED_TOOLING:
            raise ValueError(f"{identity}: usage must be {NON_DISTRIBUTED_TOOLING}")

        raw_licenses = value["licenses"]
        if not isinstance(raw_licenses, list) or not raw_licenses:
            raise ValueError(f"{identity}: exception must contain a non-empty licenses list")
        licenses: set[str] = set()
        for raw_license in raw_licenses:
            if (
                not isinstance(raw_license, str)
                or not raw_license.strip()
                or EXPRESSION_TOKEN_RE.fullmatch(raw_license) is None
                or raw_license.upper() in EXPRESSION_OPERATORS
                or raw_license.upper() in IGNORED_LICENSE_VALUES
            ):
                raise ValueError(f"{identity}: exception licenses must be individual identifiers")
            licenses.add(raw_license)
        if len(licenses) != len(raw_licenses):
            raise ValueError(f"{identity}: exception licenses must be unique")

        evidence = value["evidence"]
        if not isinstance(evidence, str):
            raise ValueError(f"{identity}: exception must use an HTTPS evidence URL")
        parsed_evidence = urlsplit(evidence)
        if parsed_evidence.scheme != "https" or not parsed_evidence.netloc:
            raise ValueError(f"{identity}: exception must use an HTTPS evidence URL")
        exceptions[identity] = licenses
    return exceptions


def _expression_tokens(value: str) -> set[str]:
    tokens = set()
    for token in EXPRESSION_TOKEN_RE.findall(value):
        upper = token.upper()
        if upper in EXPRESSION_OPERATORS or upper in IGNORED_LICENSE_VALUES:
            continue
        tokens.add(token)
    return tokens


def _license_name_tokens(value: str) -> set[str]:
    candidate = value.strip()
    if candidate.upper() in IGNORED_LICENSE_VALUES:
        return set()
    return set(PYPI_LICENSE_CLASSIFIER_ALIASES.get(candidate, {candidate}))


def _cyclonedx_component_licenses(component: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for entry in component.get("licenses") or []:
        if not isinstance(entry, dict):
            continue
        expression = entry.get("expression")
        if isinstance(expression, str):
            tokens.update(_expression_tokens(expression))
        license_meta = entry.get("license")
        if isinstance(license_meta, dict):
            license_id = license_meta.get("id")
            license_name = license_meta.get("name")
            if isinstance(license_id, str) and license_id.strip():
                tokens.update(_expression_tokens(license_id))
            elif isinstance(license_name, str):
                tokens.update(_license_name_tokens(license_name))
    return tokens


def _iter_cyclonedx_components(
    document: dict[str, Any],
) -> list[tuple[str, str, str | None, set[str]]]:
    components = document.get("components")
    if not isinstance(components, list):
        return []
    entries: list[tuple[str, str, str | None, set[str]]] = []
    for component in components:
        if not isinstance(component, dict):
            continue
        name = str(component.get("name") or component.get("bom-ref") or "<unknown>")
        version = str(component.get("version") or "<unknown>")
        raw_purl = component.get("purl")
        purl = raw_purl.strip() if isinstance(raw_purl, str) and raw_purl.strip() else None
        entries.append((name, version, purl, _cyclonedx_component_licenses(component)))
    return entries


def _spdx_package_licenses(package: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for key in ("licenseDeclared", "licenseConcluded"):
        value = package.get(key)
        if isinstance(value, str):
            tokens.update(_expression_tokens(value))
    return tokens


def _spdx_package_purl(package: dict[str, Any]) -> str | None:
    for reference in package.get("externalRefs") or []:
        if isinstance(reference, dict) and reference.get("referenceType") == "purl":
            locator = reference.get("referenceLocator")
            if isinstance(locator, str) and locator.strip():
                return locator.strip()
    return None


def _iter_spdx_packages(
    document: dict[str, Any],
) -> list[tuple[str, str, str | None, set[str]]]:
    packages = document.get("packages")
    if not isinstance(packages, list):
        return []
    described_ids = {
        str(identifier)
        for identifier in document.get("documentDescribes") or []
        if str(identifier).strip()
    }
    entries: list[tuple[str, str, str | None, set[str]]] = []
    for package in packages:
        if not isinstance(package, dict):
            continue
        if str(package.get("SPDXID") or "") in described_ids:
            continue
        name = str(package.get("name") or "").strip()
        if not name:
            continue
        version = str(package.get("versionInfo") or "<unknown>")
        entries.append(
            (
                name,
                version,
                _spdx_package_purl(package),
                _spdx_package_licenses(package),
            )
        )
    return entries


def _iter_sbom_entries(
    document: dict[str, Any],
) -> list[tuple[str, str, str | None, set[str]]]:
    if isinstance(document.get("components"), list):
        return _iter_cyclonedx_components(document)
    if isinstance(document.get("packages"), list):
        return _iter_spdx_packages(document)
    raise ValueError("Unsupported SBOM format: expected CycloneDX components or SPDX packages")


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print(
            "usage: python tools/check_dependency_licenses.py "
            "<allowlist> <overrides> <copyleft-exceptions> <sbom> [<sbom> ...]",
            file=sys.stderr,
        )
        return 2

    allowlist_path = Path(argv[1])
    overrides_path = Path(argv[2])
    copyleft_exceptions_path = Path(argv[3])
    sbom_paths = [Path(value) for value in argv[4:]]
    allowed = _load_allowlist(allowlist_path)
    overrides = _load_overrides(overrides_path)
    copyleft_exceptions = _load_copyleft_exceptions(copyleft_exceptions_path)

    redundant = {
        identity: sorted(licenses & allowed)
        for identity, licenses in copyleft_exceptions.items()
        if licenses & allowed
    }
    if redundant:
        details = "; ".join(
            f"{identity}: {', '.join(licenses)}" for identity, licenses in sorted(redundant.items())
        )
        raise ValueError(f"Copyleft exceptions duplicate globally allowed licenses: {details}")

    failures: list[str] = []
    used_overrides: set[str] = set()
    used_copyleft_exceptions: dict[str, set[str]] = {}
    for sbom_path in sbom_paths:
        document = json.loads(sbom_path.read_text(encoding="utf-8"))
        for name, version, purl, detected_licenses in _iter_sbom_entries(document):
            display_name = f"{name}@{version}"
            licenses = overrides.get(purl, detected_licenses) if purl else detected_licenses
            if purl is not None and purl in overrides:
                used_overrides.add(purl)
            if version == "<unknown>":
                failures.append(f"{sbom_path}: {display_name}: missing version metadata")
            if not licenses:
                failures.append(f"{sbom_path}: {display_name}: missing license metadata")
                continue
            package_exceptions = copyleft_exceptions.get(purl, set()) if purl else set()
            applied_exceptions = licenses & package_exceptions
            if purl is not None and applied_exceptions:
                used_copyleft_exceptions.setdefault(purl, set()).update(applied_exceptions)
            disallowed = sorted(licenses - allowed - package_exceptions)
            if disallowed:
                failures.append(
                    f"{sbom_path}: {display_name}: disallowed licenses {', '.join(disallowed)}"
                )
    for identity in sorted(set(overrides) - used_overrides):
        failures.append(f"unused or stale license override: {identity}")
    for identity, licenses in sorted(copyleft_exceptions.items()):
        unused = sorted(licenses - used_copyleft_exceptions.get(identity, set()))
        if unused:
            failures.append(f"unused or stale copyleft exception: {identity}: {', '.join(unused)}")

    if failures:
        print("Dependency license allowlist violations detected:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
