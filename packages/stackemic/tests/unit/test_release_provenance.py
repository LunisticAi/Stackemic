from __future__ import annotations

import base64
import json

import pytest

from tools.release_registry import (
    RegistryError,
    RemoteProvenance,
    parse_npm_provenance,
)
from tools.verify_pypi_provenance import (
    PyPIProvenanceError,
    validate_pypi_identity,
)

REPOSITORY = "LunisticAi/Stackemic"
WORKFLOW = "release.yml"
TAG = "v0.3.0"
REF = f"refs/tags/{TAG}"
COMMIT = "a" * 40


def _npm_attestations(*, commit: str = COMMIT, ref: str = REF) -> dict:
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": "package.tgz", "digest": {"sha512": "digest"}}],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "externalParameters": {
                    "workflow": {
                        "repository": f"https://github.com/{REPOSITORY}",
                        "path": f".github/workflows/{WORKFLOW}",
                        "ref": ref,
                    }
                },
                "resolvedDependencies": [
                    {
                        "uri": (f"git+https://github.com/{REPOSITORY}@{ref}"),
                        "digest": {"gitCommit": commit},
                    }
                ],
            }
        },
    }
    encoded = base64.b64encode(json.dumps(statement).encode()).decode()
    return {
        "attestations": [
            {
                "predicateType": "https://slsa.dev/provenance/v1",
                "bundle": {
                    "dsseEnvelope": {
                        "payloadType": "application/vnd.in-toto+json",
                        "payload": encoded,
                    }
                },
            }
        ]
    }


def test_npm_provenance_parser_requires_exact_workflow_ref_and_commit() -> None:
    assert parse_npm_provenance(_npm_attestations()) == RemoteProvenance(
        repository=f"https://github.com/{REPOSITORY}",
        workflow=f".github/workflows/{WORKFLOW}",
        ref=REF,
        commit=COMMIT,
    )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"attestations": []},
        _npm_attestations(commit="b" * 39),
        _npm_attestations(ref="refs/heads/main"),
    ],
)
def test_npm_provenance_parser_rejects_missing_or_malformed_identity(
    payload: dict,
) -> None:
    with pytest.raises(RegistryError):
        parse_npm_provenance(payload)


def _pypi_claims() -> dict[str, str]:
    workflow_identity = f"https://github.com/{REPOSITORY}/.github/workflows/{WORKFLOW}@{REF}"
    return {
        "1.3.6.1.4.1.57264.1.9": workflow_identity,
        "1.3.6.1.4.1.57264.1.10": COMMIT,
        "1.3.6.1.4.1.57264.1.12": f"https://github.com/{REPOSITORY}",
        "1.3.6.1.4.1.57264.1.13": COMMIT,
        "1.3.6.1.4.1.57264.1.14": REF,
    }


def test_pypi_provenance_identity_requires_exact_publisher_and_certificate_claims() -> None:
    validate_pypi_identity(
        publisher={
            "kind": "GitHub",
            "repository": REPOSITORY,
            "workflow": WORKFLOW,
            "environment": "pypi",
        },
        claims=_pypi_claims(),
        repository=REPOSITORY,
        workflow=WORKFLOW,
        environment="pypi",
        tag=TAG,
        commit=COMMIT,
    )


@pytest.mark.parametrize(
    ("publisher_override", "claim_override"),
    [
        ({"workflow": "other.yml"}, {}),
        ({"environment": "unprotected"}, {}),
        ({}, {"1.3.6.1.4.1.57264.1.13": "b" * 40}),
        ({}, {"1.3.6.1.4.1.57264.1.14": "refs/heads/main"}),
    ],
)
def test_pypi_provenance_identity_rejects_wrong_workflow_environment_ref_or_sha(
    publisher_override: dict[str, str],
    claim_override: dict[str, str],
) -> None:
    publisher = {
        "kind": "GitHub",
        "repository": REPOSITORY,
        "workflow": WORKFLOW,
        "environment": "pypi",
        **publisher_override,
    }
    claims = {**_pypi_claims(), **claim_override}
    with pytest.raises(PyPIProvenanceError):
        validate_pypi_identity(
            publisher=publisher,
            claims=claims,
            repository=REPOSITORY,
            workflow=WORKFLOW,
            environment="pypi",
            tag=TAG,
            commit=COMMIT,
        )
