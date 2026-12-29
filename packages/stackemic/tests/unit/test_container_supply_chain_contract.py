from __future__ import annotations

import importlib.util
import io
import json
import re
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
UV_IMAGE = (
    "ghcr.io/astral-sh/uv:0.13.6@"
    "sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0"
)
REDIS_IMAGE = (
    "redis:7-alpine@sha256:e7723ff73d963f5cc6d9c4643ea3d989527a402a319239054e9472a7fb9219a2"
)


def _load_module(relative_path: str):
    path = ROOT / relative_path
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_oci_archive(path: Path, manifests: list[dict[str, object]]) -> None:
    payload = json.dumps({"schemaVersion": 2, "manifests": manifests}).encode()
    info = tarfile.TarInfo("index.json")
    info.size = len(payload)
    with tarfile.open(path, "w") as archive:
        archive.addfile(info, io.BytesIO(payload))


def test_dockerfile_uses_only_digest_pinned_images_and_no_os_package_resolver() -> None:
    dockerfile = (ROOT / "deploy/Dockerfile").read_text(encoding="utf-8")

    from_lines = [line for line in dockerfile.splitlines() if line.startswith("FROM ")]
    base = "FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
    assert from_lines == [f"FROM {UV_IMAGE} AS uv", f"{base} AS build", base]
    assert "apt-get" not in dockerfile
    assert "pip install" not in dockerfile
    assert "COPY --from=uv /uv /uvx /bin/" in dockerfile
    assert "PYTHONHASHSEED=0" in dockerfile
    assert "UV_CONCURRENT_BUILDS=1" in dockerfile
    assert "UV_CONCURRENT_INSTALLS=1" in dockerfile
    assert "UV_LINK_MODE=copy" in dockerfile
    assert "--no-cache" in dockerfile
    assert "--no-editable" in dockerfile
    assert "uv_cache.json" in dockerfile
    assert "RUN chown -R 10001:10001 /app" not in dockerfile
    assert "org.opencontainers.image.version" in dockerfile
    assert "org.opencontainers.image.revision" in dockerfile
    assert "OTEL_SERVICE_VERSION=${STACKEMIC_RELEASE_VERSION}" in dockerfile


def test_the_runtime_image_has_no_source_tree_and_no_build_tool() -> None:
    dockerfile = (ROOT / "deploy/Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile.rsplit("\nFROM ", 1)[1]

    copies = [line for line in runtime.splitlines() if line.startswith("COPY ")]
    assert [copy.split()[-1] for copy in copies] == [
        "/app/.venv/",
        "/app/examples/production_baseline/",
        "/app/deploy/",
    ]


def test_container_context_excludes_recursive_development_outputs() -> None:
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()

    assert "**/node_modules/" in dockerignore
    assert "**/dist/" in dockerignore
    assert "**/build/" in dockerignore
    assert "**/.venv/" in dockerignore
    assert "**/.pytest_cache/" in dockerignore
    assert "**/__pycache__/" in dockerignore


def test_standalone_container_healthcheck_is_readiness_not_liveness() -> None:
    dockerfile = (ROOT / "deploy/Dockerfile").read_text(encoding="utf-8")
    healthcheck = dockerfile.split("HEALTHCHECK", 1)[1].split("\n\n", 1)[0]
    probe = (ROOT / "deploy/container_healthcheck.py").read_text(encoding="utf-8")

    assert "/app/deploy/container_healthcheck.py" in healthcheck
    assert "/_stackemic/ready" in probe
    assert "/_stackemic/health" not in probe


def test_container_probe_rejects_delayed_readiness_then_accepts_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = _load_module("deploy/container_healthcheck.py")
    payloads = [
        {"ok": False, "code": "schema_not_ready"},
        {"ok": True, "code": "ok"},
    ]
    requested: list[str] = []

    class Response(io.BytesIO):
        status = 200

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_args: Any) -> None:
            self.close()

    def urlopen(url: str, *, timeout: float) -> Response:
        requested.append(url)
        assert timeout == 0.25
        return Response(json.dumps(payloads.pop(0)).encode())

    monkeypatch.setattr(probe.urllib.request, "urlopen", urlopen)

    assert probe.probe_readiness("http://container", timeout=0.25) is False
    assert probe.probe_readiness("http://container", timeout=0.25) is True
    assert requested == [
        "http://container/_stackemic/ready",
        "http://container/_stackemic/ready",
    ]


def test_compose_requires_release_identity_and_has_no_development_fallback() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8"))
    stackemic = compose["services"]["stackemic"]

    assert stackemic["build"]["args"] == {
        "STACKEMIC_RELEASE_VERSION": "${STACKEMIC_RELEASE_VERSION:?required}",
        "STACKEMIC_RELEASE_REVISION": "${STACKEMIC_RELEASE_REVISION:?required}",
        "SOURCE_DATE_EPOCH": "${SOURCE_DATE_EPOCH:?required}",
    }
    assert stackemic["environment"]["OTEL_SERVICE_VERSION"] == (
        "${STACKEMIC_RELEASE_VERSION:?required}"
    )
    assert "development" not in (ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8")


def test_ci_pins_runner_policy_and_service_image_digest() -> None:
    workflow_paths = sorted((ROOT / ".github/workflows").glob("*.yml"))
    workflow_text = "\n".join(path.read_text(encoding="utf-8") for path in workflow_paths)
    reusable = yaml.load(
        (ROOT / ".github/workflows/reusable-validate.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )

    assert "ubuntu-latest" not in workflow_text
    assert reusable["jobs"]["python-tests"]["services"]["redis"]["image"] == (REDIS_IMAGE)


def test_container_validation_builds_twice_and_checks_release_identity() -> None:
    workflow = (ROOT / ".github/workflows/container-baseline.yml").read_text(encoding="utf-8")
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    exercise = (ROOT / "deploy/exercise_container_baseline.sh").read_text(encoding="utf-8")
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "tools/verify_container_reproducibility.py" in workflow
    assert "--build-arg STACKEMIC_RELEASE_VERSION" in release
    assert "--output type=docker,dest=" in release
    assert "rewrite-timestamp=true" in release
    assert "docker load --input" in release
    assert "org.opencontainers.image.version" in exercise
    assert "service.version" in exercise
    assert "tools/verify_container_reproducibility.py" in makefile


@pytest.mark.parametrize(
    ("name", "job", "export"),
    [
        ("container-baseline.yml", "container-baseline", "verify_container_reproducibility.py"),
        ("release.yml", "container-build", "docker buildx build"),
    ],
)
def test_an_image_export_to_a_file_uses_the_pinned_builder(
    name: str, job: str, export: str
) -> None:
    text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    steps = yaml.safe_load(text)["jobs"][job]["steps"]
    commands = [step.get("run", "") for step in steps]
    [create] = [index for index, run in enumerate(commands) if "buildx create" in run]
    [build] = [index for index, run in enumerate(commands) if export in run]
    assert create < build
    assert "--name stackemic " in commands[create]
    assert re.search(r"moby/buildkit:v[0-9.]+@sha256:[0-9a-f]{64}", commands[create])
    assert steps[build]["env"]["BUILDX_BUILDER"] == "stackemic"


def test_reproducibility_build_normalizes_export_timestamps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    verifier = _load_module("tools/verify_container_reproducibility.py")
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: Any) -> None:
        commands.append(command)

    monkeypatch.setattr(verifier.subprocess, "run", run)
    destination = tmp_path / "image.oci.tar"
    verifier._build(
        destination,
        context=ROOT,
        dockerfile=ROOT / "deploy/Dockerfile",
        platform="linux/amd64",
        version="1.2.3",
        revision="abc123",
        source_date_epoch=1_700_000_000,
    )

    assert commands == [
        [
            "docker",
            "buildx",
            "build",
            "--no-cache",
            "--pull=false",
            "--provenance=false",
            "--sbom=false",
            "--platform",
            "linux/amd64",
            "--build-arg",
            "STACKEMIC_RELEASE_VERSION=1.2.3",
            "--build-arg",
            "STACKEMIC_RELEASE_REVISION=abc123",
            "--build-arg",
            "SOURCE_DATE_EPOCH=1700000000",
            "--file",
            str(ROOT / "deploy/Dockerfile"),
            "--output",
            f"type=oci,dest={destination},rewrite-timestamp=true",
            str(ROOT),
        ]
    ]


def test_oci_manifest_reader_accepts_one_image_manifest(tmp_path: Path) -> None:
    verifier = _load_module("tools/verify_container_reproducibility.py")
    archive = tmp_path / "image.oci.tar"
    digest = "sha256:" + "a" * 64
    _write_oci_archive(
        archive,
        [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": digest,
                "size": 42,
            }
        ],
    )

    assert verifier.manifest_digest(archive) == digest


@pytest.mark.parametrize(
    "manifests",
    [
        [],
        [
            {
                "mediaType": "application/vnd.in-toto+json",
                "digest": "sha256:" + "b" * 64,
                "size": 42,
            }
        ],
        [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": "sha256:" + "c" * 64,
                "size": 42,
            },
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": "sha256:" + "d" * 64,
                "size": 42,
            },
        ],
    ],
)
def test_oci_manifest_reader_rejects_ambiguous_or_non_image_indexes(
    tmp_path: Path, manifests: list[dict[str, object]]
) -> None:
    verifier = _load_module("tools/verify_container_reproducibility.py")
    archive = tmp_path / "image.oci.tar"
    _write_oci_archive(archive, manifests)

    with pytest.raises(ValueError, match="exactly one OCI image manifest"):
        verifier.manifest_digest(archive)
