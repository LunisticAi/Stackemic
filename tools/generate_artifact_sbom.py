#!/usr/bin/env python3
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
import tarfile
import zipfile
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, quote, unquote

MAX_ARCHIVE_MEMBERS = 10_000
MAX_ARCHIVE_TOTAL_SIZE = 2 * 1024 * 1024 * 1024


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _purl(record: dict[str, Any]) -> str | None:
    for reference in record.get("externalRefs", []):
        if reference.get("referenceType") == "purl":
            value = reference.get("referenceLocator")
            if isinstance(value, str) and value:
                return value
    return None


def _purl_version(purl: str) -> str:
    base, _, qualifiers = purl.partition("?")
    version = unquote(base.rpartition("@")[2])
    # A Debian purl keeps the epoch of the version in a qualifier.
    epoch = parse_qs(qualifiers).get("epoch")
    return f"{epoch[0]}:{version}" if epoch else version


def _external_refs(purl: str) -> list[dict[str, str]]:
    return [
        {
            "referenceCategory": "PACKAGE-MANAGER",
            "referenceType": "purl",
            "referenceLocator": purl,
        }
    ]


def _component_record(
    *,
    name: str,
    version: str,
    license_expression: str,
    purl: str,
    checksum: str | None = None,
    artifact_name: str | None = None,
) -> dict[str, Any]:
    identity = hashlib.sha256(purl.encode()).hexdigest()[:24]
    record: dict[str, Any] = {
        "SPDXID": f"SPDXRef-Package-{identity}",
        "name": name,
        "versionInfo": version,
        "downloadLocation": "NOASSERTION",
        "filesAnalyzed": False,
        "licenseConcluded": license_expression,
        "licenseDeclared": license_expression,
        "copyrightText": "NOASSERTION",
        "externalRefs": _external_refs(purl),
    }
    if checksum is not None:
        record["checksums"] = [{"algorithm": "SHA256", "checksumValue": checksum}]
    if artifact_name is not None:
        record["packageFileName"] = artifact_name
    return record


def _metadata_license(metadata: Any) -> str:
    expression = metadata.get("License-Expression") or metadata.get("License")
    if isinstance(expression, str) and expression.strip() and expression.strip() != "UNKNOWN":
        return expression.strip()
    classifier_licenses = {
        "License :: OSI Approved :: Apache Software License": "Apache-2.0",
        "License :: OSI Approved :: BSD License": "BSD-3-Clause",
        "License :: OSI Approved :: MIT License": "MIT",
        "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
        "License :: Python Software Foundation License": "PSF-2.0",
    }
    for classifier in metadata.get_all("Classifier", []):
        if classifier in classifier_licenses:
            return classifier_licenses[classifier]
    raise ValueError(f"component {metadata.get('Name', '<unknown>')} has no license conclusion")


def _wheel_metadata(value: bytes, *, source: str) -> Any:
    try:
        with zipfile.ZipFile(BytesIO(value)) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"archive contains too many files: {source}")
            if sum(member.file_size for member in members) > MAX_ARCHIVE_TOTAL_SIZE:
                raise ValueError(f"archive expands beyond SBOM limit: {source}")
            names = [
                member.filename
                for member in members
                if not member.is_dir() and member.filename.endswith(".dist-info/METADATA")
            ]
            if len(names) != 1:
                raise ValueError(f"wheel must contain one METADATA file: {source}")
            return BytesParser(policy=policy.default).parsebytes(archive.read(names[0]))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"wheel is unreadable: {source}") from exc


def _python_component(
    metadata: Any,
    *,
    checksum: str | None = None,
    artifact_name: str | None = None,
) -> dict[str, Any]:
    name = str(metadata.get("Name", "")).strip()
    version = str(metadata.get("Version", "")).strip()
    if not name or not version:
        raise ValueError("Python artifact metadata must include name and version")
    package_purl = f"pkg:pypi/{quote(_canonical_name(name), safe='')}@{quote(version, safe='')}"
    if artifact_name is not None:
        package_purl += f"?artifact={quote(artifact_name, safe='')}"
    return _component_record(
        name=name,
        version=version,
        license_expression=_metadata_license(metadata),
        purl=package_purl,
        checksum=checksum,
        artifact_name=artifact_name,
    )


def _sdist_metadata(path: Path) -> Any | None:
    try:
        with tarfile.open(path, "r:*") as archive:
            members = archive.getmembers()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"archive contains too many files: {path.name}")
            if sum(member.size for member in members if member.isfile()) > MAX_ARCHIVE_TOTAL_SIZE:
                raise ValueError(f"archive expands beyond SBOM limit: {path.name}")
            # setuptools keeps a second copy in the .egg-info directory.
            matches = [
                member
                for member in members
                if member.isfile()
                and len(Path(member.name).parts) == 2
                and Path(member.name).name == "PKG-INFO"
            ]
            if not matches:
                return None
            if len(matches) != 1:
                raise ValueError(f"sdist must contain one PKG-INFO file: {path.name}")
            handle = archive.extractfile(matches[0])
            if handle is None:
                raise ValueError(f"sdist PKG-INFO is unreadable: {path.name}")
            return BytesParser(policy=policy.default).parsebytes(handle.read())
    except tarfile.TarError as exc:
        raise ValueError(f"archive is unreadable: {path.name}") from exc


def _npm_package(path: Path) -> dict[str, Any]:
    try:
        with tarfile.open(path, "r:*") as archive:
            matches = [
                member
                for member in archive.getmembers()
                if member.isfile() and member.name == "package/package.json"
            ]
            if len(matches) != 1:
                raise ValueError(f"npm artifact must contain package/package.json: {path.name}")
            handle = archive.extractfile(matches[0])
            if handle is None:
                raise ValueError(f"npm package metadata is unreadable: {path.name}")
            package = json.loads(handle.read())
    except (tarfile.TarError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"npm artifact is unreadable: {path.name}") from exc
    name = package.get("name")
    version = package.get("version")
    license_expression = package.get("license")
    if not all(isinstance(value, str) and value for value in (name, version, license_expression)):
        raise ValueError(f"npm artifact must include name, version, and license: {path.name}")
    package_purl = (
        f"pkg:npm/{quote(name, safe='/')}@{quote(version, safe='')}"
        f"?artifact={quote(path.name, safe='')}"
    )
    return _component_record(
        name=name,
        version=version,
        license_expression=license_expression,
        purl=package_purl,
        checksum=_sha256(path),
        artifact_name=path.name,
    )


def _vsix_components(path: Path) -> list[dict[str, Any]]:
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"archive contains too many files: {path.name}")
            if sum(member.file_size for member in members) > MAX_ARCHIVE_TOTAL_SIZE:
                raise ValueError(f"archive expands beyond SBOM limit: {path.name}")
            package = json.loads(archive.read("extension/package.json"))
            nested_wheels = [
                (member.filename, archive.read(member))
                for member in members
                if not member.is_dir() and member.filename.endswith(".whl")
            ]
    except (KeyError, json.JSONDecodeError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        raise ValueError(f"VSIX metadata is unreadable: {path.name}") from exc
    name = package.get("name")
    publisher = package.get("publisher")
    version = package.get("version")
    license_expression = package.get("license")
    if not all(
        isinstance(value, str) and value for value in (name, publisher, version, license_expression)
    ):
        raise ValueError(f"VSIX must include publisher, name, version, and license: {path.name}")
    package_purl = (
        f"pkg:generic/{quote(publisher, safe='')}/{quote(name, safe='')}@{quote(version, safe='')}"
        f"?artifact={quote(path.name, safe='')}"
    )
    records = [
        _component_record(
            name=f"{name}-vscode",
            version=version,
            license_expression=license_expression,
            purl=package_purl,
            checksum=_sha256(path),
            artifact_name=path.name,
        )
    ]
    for member_name, value in nested_wheels:
        records.append(
            _python_component(
                _wheel_metadata(value, source=f"{path.name}!/{member_name}"),
                checksum=_sha256_bytes(value),
            )
        )
    return records


def _artifact_components(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".whl":
        value = path.read_bytes()
        return [
            _python_component(
                _wheel_metadata(value, source=path.name),
                checksum=_sha256_bytes(value),
                artifact_name=path.name,
            )
        ]
    if path.suffix == ".vsix":
        return _vsix_components(path)
    if path.name.endswith(".tar.gz"):
        metadata = _sdist_metadata(path)
        if metadata is None:
            raise ValueError(f"source distribution has no PKG-INFO: {path.name}")
        return [
            _python_component(
                metadata,
                checksum=_sha256(path),
                artifact_name=path.name,
            )
        ]
    if path.suffix == ".tgz":
        return [_npm_package(path)]
    raise ValueError(f"unsupported release artifact: {path.name}")


def _license_from_cyclonedx(component: dict[str, Any]) -> str | None:
    expressions: list[str] = []
    for item in component.get("licenses", []):
        expression = item.get("expression")
        if isinstance(expression, str) and expression:
            expressions.append(expression)
            continue
        license_value = item.get("license", {})
        identifier = license_value.get("id")
        if isinstance(identifier, str) and identifier:
            expressions.append(identifier)
            continue
        name = license_value.get("name")
        if isinstance(name, str) and name:
            slug = re.sub(r"[^A-Za-z0-9.-]+", "-", name).strip("-")
            expressions.append(f"LicenseRef-{slug}")
    return " AND ".join(dict.fromkeys(expressions)) or None


def _load_overrides(paths: Iterable[Path]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for path in paths:
        for purl, record in json.loads(path.read_text(encoding="utf-8")).items():
            licenses = record.get("licenses", [])
            if licenses:
                overrides[purl] = " AND ".join(licenses)
    return overrides


def _import_components(path: Path, overrides: dict[str, str]) -> list[dict[str, Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    records: list[dict[str, Any]] = []
    if document.get("spdxVersion") == "SPDX-2.3":
        for package in document.get("packages", []):
            package_purl = _purl(package)
            name = package.get("name")
            version = package.get("versionInfo")
            license_expression = overrides.get(package_purl or "")
            if license_expression is None:
                for key in ("licenseConcluded", "licenseDeclared"):
                    candidate = package.get(key)
                    if isinstance(candidate, str) and candidate not in {"", "NOASSERTION", "NONE"}:
                        license_expression = candidate
                        break
            if not isinstance(name, str) or not name:
                continue
            if not isinstance(version, str) or not version:
                continue
            if not isinstance(package_purl, str) or not package_purl:
                continue
            if license_expression is None:
                raise ValueError(f"component {name} has no license conclusion")
            records.append(
                _component_record(
                    name=name,
                    version=version,
                    license_expression=license_expression,
                    purl=package_purl,
                )
            )
        return records
    if document.get("bomFormat") == "CycloneDX":
        pending = list(document.get("components", []))
        while pending:
            component = pending.pop()
            pending.extend(component.get("components", []))
            package_purl = component.get("purl")
            name = component.get("name")
            version = component.get("version")
            license_expression = overrides.get(package_purl or "") or _license_from_cyclonedx(
                component
            )
            if not all(isinstance(value, str) and value for value in (name, version, package_purl)):
                continue
            if license_expression is None:
                raise ValueError(f"component {name} has no license conclusion")
            records.append(
                _component_record(
                    name=name,
                    version=version,
                    license_expression=license_expression,
                    purl=package_purl,
                )
            )
        return records
    raise ValueError(f"component SBOM is not SPDX 2.3 or CycloneDX: {path}")


def validate_spdx_document(
    document: dict[str, Any],
    *,
    required_components: list[str],
    minimum_components: int,
) -> None:
    if document.get("spdxVersion") != "SPDX-2.3":
        raise ValueError("SBOM must use SPDX-2.3")
    if document.get("dataLicense") != "CC0-1.0":
        raise ValueError("SBOM must use CC0-1.0 data license")
    packages = document.get("packages")
    if not isinstance(packages, list) or len(packages) < minimum_components:
        raise ValueError(f"SBOM must contain at least {minimum_components} components")
    names: set[str] = set()
    identifiers: set[str] = set()
    for package in packages:
        identifier = package.get("SPDXID")
        name = package.get("name")
        version = package.get("versionInfo")
        package_purl = _purl(package)
        license_expression = package.get("licenseConcluded")
        if not isinstance(identifier, str) or not identifier.startswith("SPDXRef-"):
            raise ValueError("every component must have an SPDXID")
        if identifier in identifiers:
            raise ValueError(f"duplicate SPDXID: {identifier}")
        identifiers.add(identifier)
        if not isinstance(name, str) or not name:
            raise ValueError("every component must have a name")
        names.add(_canonical_name(name))
        if not isinstance(package_purl, str) or "@" not in package_purl:
            raise ValueError(f"component {name} must have a versioned purl")
        if not isinstance(version, str) or not version:
            raise ValueError(f"component {name} must have a version")
        if _purl_version(package_purl) != version:
            raise ValueError(f"component {name} purl does not match its version")
        if not isinstance(license_expression, str) or license_expression in {
            "",
            "NOASSERTION",
            "NONE",
        }:
            raise ValueError(f"component {name} must have a license conclusion")
    missing = {
        required for required in required_components if _canonical_name(required) not in names
    }
    if missing:
        raise ValueError(f"SBOM is missing required components: {sorted(missing)!r}")


def build_sbom(
    paths: list[Path],
    *,
    component_sboms: list[Path] | None = None,
    license_overrides: Iterable[Path] = (),
    required_components: list[str] | None = None,
    components_only: bool = False,
) -> dict[str, Any]:
    files = [path.resolve() for path in paths]
    if (not files and not components_only) or any(not path.is_file() for path in files):
        raise ValueError("every SBOM subject must be an existing file")
    names = [path.name for path in files]
    if len(names) != len(set(names)):
        raise ValueError("artifact basenames must be unique")

    artifact_records: list[dict[str, Any]] = []
    for path in sorted(files, key=lambda item: item.name):
        artifact_records.extend(_artifact_components(path))
    overrides = _load_overrides(license_overrides)
    dependency_records: list[dict[str, Any]] = []
    for component_sbom in component_sboms or []:
        dependency_records.extend(_import_components(component_sbom, overrides))

    records: list[dict[str, Any]] = []
    seen_purls: set[str] = set()
    for record in artifact_records + dependency_records:
        package_purl = _purl(record)
        if package_purl is None or package_purl in seen_purls:
            continue
        seen_purls.add(package_purl)
        records.append(record)
    records.sort(key=lambda record: (_canonical_name(record["name"]), _purl(record) or ""))
    namespace_hash = hashlib.sha256(
        "\n".join(_purl(record) or "" for record in records).encode()
    ).hexdigest()
    artifact_ids = {record["SPDXID"] for record in records if "packageFileName" in record}
    dependency_ids = [
        record["SPDXID"] for record in records if record["SPDXID"] not in artifact_ids
    ]
    relationships = [
        {
            "spdxElementId": "SPDXRef-DOCUMENT",
            "relationshipType": "DESCRIBES",
            "relatedSpdxElement": record["SPDXID"],
        }
        for record in records
    ]
    relationships.extend(
        {
            "spdxElementId": artifact_id,
            "relationshipType": "DEPENDS_ON",
            "relatedSpdxElement": dependency_id,
        }
        for artifact_id in sorted(artifact_ids)
        for dependency_id in dependency_ids
    )
    epoch = int(os.getenv("SOURCE_DATE_EPOCH", "0"))
    created = datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    document = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "Stackemic exact release artifact components",
        "documentNamespace": f"https://github.com/LunisticAi/Stackemic/sbom/{namespace_hash}",
        "creationInfo": {"created": created, "creators": ["Tool: stackemic-artifact-sbom"]},
        "packages": records,
        "relationships": relationships,
    }
    validate_spdx_document(
        document,
        required_components=required_components or [],
        minimum_components=max(1, len(files)),
    )
    return document


def _expand_artifacts(values: list[Path]) -> list[Path]:
    expanded: list[Path] = []
    for value in values:
        pattern = str(value)
        if glob.has_magic(pattern):
            matches = [Path(match) for match in glob.glob(pattern)]
            if not matches:
                raise ValueError(f"artifact pattern matched no files: {pattern}")
            expanded.extend(matches)
        else:
            expanded.append(value)
    return expanded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate validated component SPDX SBOMs")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--validate-only", type=Path)
    parser.add_argument("--component-sbom", action="append", default=[], type=Path)
    parser.add_argument("--license-overrides", action="append", default=[], type=Path)
    parser.add_argument("--require-component", action="append", default=[])
    parser.add_argument("--minimum-components", default=1, type=int)
    parser.add_argument("--components-only", action="store_true")
    parser.add_argument("artifacts", nargs="*", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.validate_only is not None:
            document = json.loads(args.validate_only.read_text(encoding="utf-8"))
            validate_spdx_document(
                document,
                required_components=args.require_component,
                minimum_components=args.minimum_components,
            )
            return 0
        if not args.artifacts and not args.components_only:
            raise ValueError("at least one release artifact is required")
        if args.components_only and not args.component_sbom:
            raise ValueError("components-only generation requires a component SBOM")
        if args.components_only and args.artifacts:
            raise ValueError("components-only generation does not accept release artifacts")
        payload = build_sbom(
            _expand_artifacts(args.artifacts),
            component_sboms=args.component_sbom,
            license_overrides=args.license_overrides,
            required_components=args.require_component,
            components_only=args.components_only,
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    assert args.output is not None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
