from __future__ import annotations

import argparse
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping

from tools.release_bundle import verify_release_bundle

PYPI_PUBLISH_V1 = "https://docs.pypi.org/attestations/publish/v1"
MAX_PROVENANCE_BYTES = 16 * 1024 * 1024
USER_AGENT = "stackemic-pypi-provenance-verifier/1"
_TAG_PATTERN = re.compile(r"^v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_CLAIM_BUILD_SIGNER_URI = "1.3.6.1.4.1.57264.1.9"
_CLAIM_BUILD_SIGNER_DIGEST = "1.3.6.1.4.1.57264.1.10"
_CLAIM_SOURCE_REPOSITORY_URI = "1.3.6.1.4.1.57264.1.12"
_CLAIM_SOURCE_REPOSITORY_DIGEST = "1.3.6.1.4.1.57264.1.13"
_CLAIM_SOURCE_REPOSITORY_REF = "1.3.6.1.4.1.57264.1.14"


class PyPIProvenanceError(RuntimeError):
    pass


def validate_pypi_identity(
    *,
    publisher: Mapping[str, Any],
    claims: Mapping[str, str],
    repository: str,
    workflow: str,
    environment: str,
    tag: str,
    commit: str,
) -> None:
    """Require the exact Trusted Publisher and Fulcio source identity."""
    if _TAG_PATTERN.fullmatch(tag) is None:
        raise PyPIProvenanceError(f"invalid release tag: {tag}")
    if _COMMIT_PATTERN.fullmatch(commit) is None:
        raise PyPIProvenanceError(f"invalid release commit: {commit}")
    expected_publisher = {
        "kind": "GitHub",
        "repository": repository,
        "workflow": workflow,
        "environment": environment,
    }
    actual_publisher = {
        key: publisher.get(key) for key in ("kind", "repository", "workflow", "environment")
    }
    if actual_publisher != expected_publisher:
        raise PyPIProvenanceError(
            "PyPI Trusted Publisher identity mismatch: "
            f"expected {expected_publisher}, got {actual_publisher}"
        )

    ref = f"refs/tags/{tag}"
    repository_uri = f"https://github.com/{repository}"
    expected_claims = {
        _CLAIM_BUILD_SIGNER_URI: (f"{repository_uri}/.github/workflows/{workflow}@{ref}"),
        _CLAIM_BUILD_SIGNER_DIGEST: commit,
        _CLAIM_SOURCE_REPOSITORY_URI: repository_uri,
        _CLAIM_SOURCE_REPOSITORY_DIGEST: commit,
        _CLAIM_SOURCE_REPOSITORY_REF: ref,
    }
    mismatches = {
        oid: {"expected": expected, "actual": claims.get(oid)}
        for oid, expected in expected_claims.items()
        if claims.get(oid) != expected
    }
    if mismatches:
        raise PyPIProvenanceError(f"PyPI attestation certificate identity mismatch: {mismatches}")


def _fetch_provenance(
    *,
    project: str,
    version: str,
    filename: str,
    timeout: float,
) -> bytes:
    url = (
        "https://pypi.org/integrity/"
        f"{urllib.parse.quote(project, safe='')}/"
        f"{urllib.parse.quote(version, safe='')}/"
        f"{urllib.parse.quote(filename, safe='')}/provenance"
    )
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length")
            if length is not None and int(length) > MAX_PROVENANCE_BYTES:
                raise PyPIProvenanceError(f"{project}/{filename}: provenance response is too large")
            value = bytes(response.read(MAX_PROVENANCE_BYTES + 1))
    except urllib.error.HTTPError as exc:
        exc.close()
        raise PyPIProvenanceError(
            f"{project}/{filename}: PyPI provenance returned HTTP {exc.code}"
        ) from exc
    except (OSError, ValueError) as exc:
        raise PyPIProvenanceError(
            f"{project}/{filename}: unable to fetch PyPI provenance: {exc}"
        ) from exc
    if len(value) > MAX_PROVENANCE_BYTES:
        raise PyPIProvenanceError(f"{project}/{filename}: provenance response is too large")
    return value


def verify_pypi_provenance(
    bundle_root: Path,
    *,
    repository: str,
    workflow: str,
    environment: str,
    timeout: float = 30.0,
) -> int:
    """Cryptographically verify every release artifact and its exact identity."""
    try:
        from pydantic import ValidationError
        from pypi_attestations import (
            AttestationError,
            AttestationType,
            Distribution,
            Provenance,
        )
    except ImportError as exc:  # pragma: no cover - release environment contract
        raise PyPIProvenanceError(
            "pypi-attestations is required to verify PyPI provenance"
        ) from exc

    bundle_root = bundle_root.resolve()
    manifest = verify_release_bundle(bundle_root)
    release = manifest["release"]
    if release.get("repository") != repository:
        raise PyPIProvenanceError(
            "release manifest repository does not match the expected publisher"
        )
    verified = 0
    for artifact in manifest["artifacts"]:
        if artifact.get("ecosystem") != "python":
            continue
        path = bundle_root / str(artifact["path"])
        raw = _fetch_provenance(
            project=str(artifact["project"]),
            version=str(artifact["version"]),
            filename=path.name,
            timeout=timeout,
        )
        try:
            provenance = Provenance.model_validate_json(raw)
        except (ValidationError, json.JSONDecodeError) as exc:
            raise PyPIProvenanceError(
                f"{artifact['project']}/{path.name}: invalid PyPI provenance"
            ) from exc
        if len(provenance.attestation_bundles) != 1:
            raise PyPIProvenanceError(
                f"{artifact['project']}/{path.name}: expected exactly one attestation bundle"
            )
        attestation_bundle = provenance.attestation_bundles[0]
        publisher = attestation_bundle.publisher.model_dump()
        if len(attestation_bundle.attestations) != 1:
            raise PyPIProvenanceError(
                f"{artifact['project']}/{path.name}: expected exactly one attestation"
            )
        attestation = attestation_bundle.attestations[0]
        distribution = Distribution.from_file(path)
        try:
            predicate_type, _ = attestation.verify(
                attestation_bundle.publisher,
                distribution,
            )
        except AttestationError as exc:
            raise PyPIProvenanceError(
                f"{artifact['project']}/{path.name}: cryptographic verification failed"
            ) from exc
        if predicate_type != AttestationType.PYPI_PUBLISH_V1.value:
            raise PyPIProvenanceError(
                f"{artifact['project']}/{path.name}: unexpected predicate {predicate_type}"
            )
        validate_pypi_identity(
            publisher=publisher,
            claims=attestation.certificate_claims,
            repository=repository,
            workflow=workflow,
            environment=environment,
            tag=str(release["tag"]),
            commit=str(release["commit"]),
        )
        verified += 1
    if verified == 0:
        raise PyPIProvenanceError("release bundle contains no Python artifacts")
    return verified


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Verify every PyPI attestation against the immutable release bundle "
            "and exact GitHub Trusted Publisher identity."
        )
    )
    parser.add_argument("--bundle-root", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--workflow", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    count = verify_pypi_provenance(
        args.bundle_root,
        repository=args.repository,
        workflow=args.workflow,
        environment=args.environment,
        timeout=args.timeout,
    )
    print(f"verified {count} exact PyPI Trusted Publisher attestations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
