from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Protocol, Sequence

from tools.release_bundle import (
    NPM_PROJECTS,
    verify_release_bundle,
)

PUBLICATION_STAGES = ("foundation", "core", "optional", "npm")
PYTHON_STAGES = PUBLICATION_STAGES[:-1]
USER_AGENT = "stackemic-release-verifier/1"
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
RELEASE_WORKFLOW = "release.yml"
SLSA_PROVENANCE_V1 = "https://slsa.dev/provenance/v1"
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_TAG_REF_PATTERN = re.compile(
    r"^refs/tags/v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$"
)
_GITHUB_REPOSITORY_PATTERN = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_WORKFLOW_PATTERN = re.compile(r"^\.github/workflows/[A-Za-z0-9_.-]+\.(?:yml|yaml)$")


class RegistryError(RuntimeError):
    pass


class RegistryPending(RegistryError):
    pass


@dataclass(frozen=True)
class RemoteArtifact:
    filename: str
    sha256: str | None
    url: str


@dataclass(frozen=True)
class RemoteProvenance:
    repository: str
    workflow: str
    ref: str
    commit: str


@dataclass(frozen=True)
class RemoteRelease:
    artifacts: tuple[RemoteArtifact, ...]
    provenance: RemoteProvenance | None = None


@dataclass(frozen=True)
class PublicationPlan:
    missing_projects: tuple[str, ...]
    complete_projects: tuple[str, ...]

    @property
    def has_files(self) -> bool:
        return bool(self.missing_projects)


class RegistryClient(Protocol):
    def python_release(self, project: str, version: str) -> RemoteRelease | None: ...

    def npm_release(self, package: str, version: str) -> RemoteRelease | None: ...

    def download(self, url: str) -> bytes: ...


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _required_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RegistryError(f"npm provenance {label} must be an object")
    return value


def parse_npm_provenance(payload: dict[str, Any]) -> RemoteProvenance:
    """Extract the exact GitHub build identity from an npm DSSE statement."""
    raw_attestations = payload.get("attestations")
    if not isinstance(raw_attestations, list):
        raise RegistryError("npm provenance response has no attestations")
    attestations = [
        value
        for value in raw_attestations
        if isinstance(value, dict) and value.get("predicateType") == SLSA_PROVENANCE_V1
    ]
    if len(attestations) != 1:
        raise RegistryError("npm provenance must contain exactly one SLSA provenance attestation")

    bundle = _required_object(attestations[0].get("bundle"), "bundle")
    envelope = _required_object(bundle.get("dsseEnvelope"), "DSSE envelope")
    if envelope.get("payloadType") != "application/vnd.in-toto+json":
        raise RegistryError("npm provenance has an invalid DSSE payload type")
    encoded = envelope.get("payload")
    if not isinstance(encoded, str):
        raise RegistryError("npm provenance has no DSSE payload")
    try:
        statement = json.loads(base64.b64decode(encoded, validate=True))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryError("npm provenance has an invalid DSSE payload") from exc
    statement = _required_object(statement, "statement")
    if (
        statement.get("_type") != "https://in-toto.io/Statement/v1"
        or statement.get("predicateType") != SLSA_PROVENANCE_V1
    ):
        raise RegistryError("npm provenance has an invalid in-toto statement")

    predicate = _required_object(statement.get("predicate"), "predicate")
    build_definition = _required_object(
        predicate.get("buildDefinition"),
        "build definition",
    )
    external = _required_object(
        build_definition.get("externalParameters"),
        "external parameters",
    )
    workflow = _required_object(external.get("workflow"), "workflow")
    repository = workflow.get("repository")
    workflow_path = workflow.get("path")
    ref = workflow.get("ref")
    if (
        not isinstance(repository, str)
        or _GITHUB_REPOSITORY_PATTERN.fullmatch(repository) is None
        or not isinstance(workflow_path, str)
        or _WORKFLOW_PATTERN.fullmatch(workflow_path) is None
        or not isinstance(ref, str)
        or _TAG_REF_PATTERN.fullmatch(ref) is None
    ):
        raise RegistryError("npm provenance has an invalid GitHub workflow identity")

    dependencies = build_definition.get("resolvedDependencies")
    if not isinstance(dependencies, list):
        raise RegistryError("npm provenance has no resolved source dependency")
    source_uri = f"git+{repository}@{ref}"
    sources = [
        value
        for value in dependencies
        if isinstance(value, dict) and value.get("uri") == source_uri
    ]
    if len(sources) != 1:
        raise RegistryError("npm provenance must resolve exactly one matching source repository")
    digest = _required_object(sources[0].get("digest"), "source digest")
    commit = digest.get("gitCommit")
    if not isinstance(commit, str) or _COMMIT_PATTERN.fullmatch(commit) is None:
        raise RegistryError("npm provenance has an invalid source commit")
    return RemoteProvenance(repository, workflow_path, ref, commit)


def _expected_npm_provenance(manifest: dict[str, Any]) -> RemoteProvenance:
    release = manifest.get("release")
    if not isinstance(release, dict):
        raise RegistryError("manifest has no release identity")
    repository = release.get("repository")
    tag = release.get("tag")
    commit = release.get("commit")
    if (
        not isinstance(repository, str)
        or not repository
        or not isinstance(tag, str)
        or not isinstance(commit, str)
    ):
        raise RegistryError("manifest has an invalid release identity")
    expected = RemoteProvenance(
        repository=f"https://github.com/{repository}",
        workflow=f".github/workflows/{RELEASE_WORKFLOW}",
        ref=f"refs/tags/{tag}",
        commit=commit,
    )
    if (
        _GITHUB_REPOSITORY_PATTERN.fullmatch(expected.repository) is None
        or _WORKFLOW_PATTERN.fullmatch(expected.workflow) is None
        or _TAG_REF_PATTERN.fullmatch(expected.ref) is None
        or _COMMIT_PATTERN.fullmatch(expected.commit) is None
    ):
        raise RegistryError("manifest release provenance identity is invalid")
    return expected


def _safe_bundle_path(bundle_root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise RegistryError(f"invalid release artifact path: {value!r}")
    relative = PurePosixPath(value)
    if relative.is_absolute() or ".." in relative.parts or "." in relative.parts:
        raise RegistryError(f"unsafe release artifact path: {value}")
    path = bundle_root.joinpath(*relative.parts)
    if path.is_symlink() or not path.is_file():
        raise RegistryError(f"release artifact is missing: {value}")
    return path


def _validate_local_artifact(
    bundle_root: Path,
    artifact: dict[str, Any],
) -> Path:
    path = _safe_bundle_path(bundle_root, artifact.get("path"))
    content = path.read_bytes()
    expected_size = artifact.get("size")
    if len(content) != expected_size:
        raise RegistryError(
            f"{artifact.get('path')}: local size mismatch; "
            f"expected {expected_size}, got {len(content)}"
        )
    expected_digest = artifact.get("sha256")
    actual_digest = _sha256_bytes(content)
    if actual_digest != expected_digest:
        raise RegistryError(
            f"{artifact.get('path')}: local digest mismatch; "
            f"expected {expected_digest}, got {actual_digest}"
        )
    return path


def _group_python_artifacts(
    manifest: dict[str, Any],
    stages: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    invalid = sorted(set(stages) - set(PYTHON_STAGES))
    if invalid:
        raise RegistryError(f"invalid Python publication stages: {invalid}")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for artifact in manifest.get("artifacts", []):
        if (
            isinstance(artifact, dict)
            and artifact.get("ecosystem") == "python"
            and artifact.get("stage") in stages
        ):
            grouped[str(artifact["project"])].append(artifact)
    if not grouped:
        raise RegistryError(f"manifest contains no Python artifacts for stages {tuple(stages)}")
    for project, artifacts in grouped.items():
        if len(artifacts) != 2 or {item.get("kind") for item in artifacts} != {
            "wheel",
            "sdist",
        }:
            raise RegistryError(f"{project}: manifest must contain exactly one wheel and one sdist")
    return dict(sorted(grouped.items()))


def _npm_artifacts(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    artifacts = [
        artifact
        for artifact in manifest.get("artifacts", [])
        if isinstance(artifact, dict) and artifact.get("ecosystem") == "npm"
    ]
    by_project: dict[str, dict[str, Any]] = {}
    for artifact in artifacts:
        project = str(artifact.get("project"))
        if project not in NPM_PROJECTS or project in by_project:
            if project in by_project:
                raise RegistryError(f"manifest contains duplicate npm project: {project}")
            raise RegistryError("manifest contains an invalid npm artifact identity")
        if artifact.get("stage") != "npm" or artifact.get("kind") != "tarball":
            raise RegistryError("manifest contains an invalid npm artifact identity")
        by_project[project] = artifact
    if len(artifacts) != len(NPM_PROJECTS):
        raise RegistryError(f"manifest must contain exactly {len(NPM_PROJECTS)} npm artifacts")
    if set(by_project) != set(NPM_PROJECTS):
        raise RegistryError("manifest must contain all npm projects")
    return by_project


def _verify_python_remote(
    project: str,
    expected: Sequence[dict[str, Any]],
    remote: RemoteRelease | None,
    registry: RegistryClient,
) -> tuple[str, ...] | None:
    if remote is None:
        return None
    urls, missing = _inspect_python_remote(
        project,
        expected,
        remote,
        registry,
    )
    if missing:
        raise RegistryPending(f"{project}: partial registry release; missing={list(missing)}")
    return urls


def _inspect_python_remote(
    project: str,
    expected: Sequence[dict[str, Any]],
    remote: RemoteRelease | None,
    registry: RegistryClient,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    expected_by_name = {Path(str(artifact["path"])).name: artifact for artifact in expected}
    if remote is None:
        return (), tuple(sorted(expected_by_name))
    remote_by_name = {artifact.filename: artifact for artifact in remote.artifacts}
    if len(remote_by_name) != len(remote.artifacts):
        raise RegistryError(f"{project}: registry returned duplicate filenames")
    missing = sorted(set(expected_by_name) - set(remote_by_name))
    unexpected = sorted(set(remote_by_name) - set(expected_by_name))
    if unexpected:
        raise RegistryError(
            f"{project}: partial or unexpected registry release; "
            f"missing={missing}, unexpected={unexpected}"
        )

    urls = []
    for filename in sorted(remote_by_name):
        artifact = expected_by_name[filename]
        remote_artifact = remote_by_name[filename]
        expected_digest = str(artifact["sha256"])
        if remote_artifact.sha256 is not None and remote_artifact.sha256 != expected_digest:
            raise RegistryError(
                f"{project}/{filename}: registry digest mismatch; "
                f"expected {expected_digest}, got {remote_artifact.sha256}"
            )
        downloaded_digest = _sha256_bytes(registry.download(remote_artifact.url))
        if downloaded_digest != expected_digest:
            raise RegistryError(
                f"{project}/{filename}: downloaded bytes digest mismatch; "
                f"expected {expected_digest}, got {downloaded_digest}"
            )
        urls.append(remote_artifact.url)
    return tuple(sorted(urls)), tuple(missing)


def _verify_npm_remote(
    project: str,
    expected: dict[str, Any],
    remote: RemoteRelease | None,
    registry: RegistryClient,
    *,
    require_provenance: bool,
    expected_provenance: RemoteProvenance | None = None,
) -> tuple[str, ...] | None:
    if remote is None:
        return None
    if len(remote.artifacts) != 1:
        raise RegistryError(f"{project}: registry release must contain exactly one tarball")
    remote_artifact = remote.artifacts[0]
    expected_digest = str(expected["sha256"])
    if remote_artifact.sha256 is not None and remote_artifact.sha256 != expected_digest:
        raise RegistryError(
            f"{project}: registry digest mismatch; expected "
            f"{expected_digest}, got {remote_artifact.sha256}"
        )
    downloaded_digest = _sha256_bytes(registry.download(remote_artifact.url))
    if downloaded_digest != expected_digest:
        raise RegistryError(
            f"{project}: downloaded bytes digest mismatch; expected "
            f"{expected_digest}, got {downloaded_digest}"
        )
    if require_provenance:
        if expected_provenance is None:
            raise RegistryError("expected npm provenance identity is required")
        if remote.provenance is None:
            raise RegistryPending(f"{project}: registry metadata has no provenance attestation")
        if remote.provenance != expected_provenance:
            raise RegistryError(
                f"{project}: provenance identity mismatch; "
                f"expected {expected_provenance}, got {remote.provenance}"
            )
    return (remote_artifact.url,)


def _fetch_and_verify_python(
    registry: RegistryClient,
    project: str,
    version: str,
    artifacts: Sequence[dict[str, Any]],
) -> tuple[str, ...] | None:
    return _verify_python_remote(
        project,
        artifacts,
        registry.python_release(project, version),
        registry,
    )


def _prepare_outdir(outdir: Path) -> Path:
    outdir = outdir.resolve()
    if outdir.exists() and (not outdir.is_dir() or any(outdir.iterdir())):
        raise RegistryError(f"publication directory must be missing or empty: {outdir}")
    outdir.mkdir(parents=True, exist_ok=True)
    return outdir


def _copy_missing_artifacts(
    bundle_root: Path,
    outdir: Path,
    artifacts: Sequence[dict[str, Any]],
) -> None:
    for artifact in artifacts:
        source = _validate_local_artifact(bundle_root, artifact)
        destination = outdir / source.name
        if destination.exists():
            raise RegistryError(f"duplicate publication filename: {source.name}")
        shutil.copyfile(source, destination)
        if _sha256_bytes(destination.read_bytes()) != artifact["sha256"]:
            raise RegistryError(f"{source.name}: staged publication bytes changed during copy")


def plan_python_publication(
    manifest: dict[str, Any],
    bundle_root: Path,
    *,
    stage: str,
    registry: RegistryClient,
    outdir: Path,
) -> PublicationPlan:
    bundle_root = bundle_root.resolve()
    projects = _group_python_artifacts(manifest, (stage,))
    outdir = _prepare_outdir(outdir)
    missing: list[str] = []
    complete: list[str] = []
    for project, artifacts in projects.items():
        for artifact in artifacts:
            _validate_local_artifact(bundle_root, artifact)
        version = str(artifacts[0]["version"])
        urls, missing_filenames = _inspect_python_remote(
            project,
            artifacts,
            registry.python_release(project, version),
            registry,
        )
        if missing_filenames:
            missing.append(project)
            missing_set = set(missing_filenames)
            _copy_missing_artifacts(
                bundle_root,
                outdir,
                tuple(
                    artifact
                    for artifact in artifacts
                    if Path(str(artifact["path"])).name in missing_set
                ),
            )
        else:
            assert urls
            complete.append(project)
    return PublicationPlan(tuple(missing), tuple(complete))


def _retry(
    operation: Callable[[], tuple[str, ...] | None],
    *,
    label: str,
    attempts: int,
    delay: float,
    sleeper: Callable[[float], None],
) -> tuple[str, ...]:
    if attempts < 1:
        raise RegistryError("verification attempts must be at least one")
    pending: RegistryError | None = None
    for attempt in range(1, attempts + 1):
        try:
            result = operation()
        except RegistryPending as exc:
            pending = exc
        else:
            if result is not None:
                return result
            pending = RegistryPending(f"{label}: release is not visible")
        if attempt < attempts:
            sleeper(delay)
    assert pending is not None
    raise RegistryError(
        f"{label}: registry verification did not converge after {attempts} attempts: {pending}"
    ) from pending


def verify_python_publication(
    manifest: dict[str, Any],
    bundle_root: Path,
    *,
    stages: Sequence[str],
    registry: RegistryClient,
    attempts: int,
    delay: float,
    sleeper: Callable[[float], None] = time.sleep,
) -> tuple[str, ...]:
    bundle_root = bundle_root.resolve()
    projects = _group_python_artifacts(manifest, stages)
    urls: list[str] = []
    for project, artifacts in projects.items():
        for artifact in artifacts:
            _validate_local_artifact(bundle_root, artifact)
        version = str(artifacts[0]["version"])
        urls.extend(
            _retry(
                partial(
                    _fetch_and_verify_python,
                    registry,
                    project,
                    version,
                    artifacts,
                ),
                label=f"{project}=={version}",
                attempts=attempts,
                delay=delay,
                sleeper=sleeper,
            )
        )
    return tuple(sorted(urls))


def plan_npm_publication(
    manifest: dict[str, Any],
    bundle_root: Path,
    *,
    registry: RegistryClient,
    outdir: Path,
) -> PublicationPlan:
    bundle_root = bundle_root.resolve()
    outdir = _prepare_outdir(outdir)
    missing: list[str] = []
    complete: list[str] = []
    artifacts = _npm_artifacts(manifest)
    expected_provenance = _expected_npm_provenance(manifest)
    for project in NPM_PROJECTS:
        artifact = artifacts[project]
        _validate_local_artifact(bundle_root, artifact)
        remote = registry.npm_release(project, str(artifact["version"]))
        urls = _verify_npm_remote(
            project,
            artifact,
            remote,
            registry,
            require_provenance=True,
            expected_provenance=expected_provenance,
        )
        if urls is None:
            _copy_missing_artifacts(bundle_root, outdir, (artifact,))
            missing.append(project)
        else:
            complete.append(project)
    return PublicationPlan(tuple(missing), tuple(complete))


def verify_npm_publication(
    manifest: dict[str, Any],
    bundle_root: Path,
    *,
    registry: RegistryClient,
    attempts: int,
    delay: float,
    sleeper: Callable[[float], None] = time.sleep,
    require_provenance: bool = True,
) -> tuple[str, ...]:
    bundle_root = bundle_root.resolve()
    urls: list[str] = []
    artifacts = _npm_artifacts(manifest)
    expected_provenance = _expected_npm_provenance(manifest) if require_provenance else None
    for project in NPM_PROJECTS:
        artifact = artifacts[project]
        _validate_local_artifact(bundle_root, artifact)
        version = str(artifact["version"])

        def verify_project() -> tuple[str, ...] | None:
            return _verify_npm_remote(
                project,
                artifact,
                registry.npm_release(project, version),
                registry,
                require_provenance=require_provenance,
                expected_provenance=expected_provenance,
            )

        urls.extend(
            _retry(
                verify_project,
                label=f"{project}@{version}",
                attempts=attempts,
                delay=delay,
                sleeper=sleeper,
            )
        )
    return tuple(urls)


class PublicRegistryClient:
    def __init__(self, *, timeout: float = 30.0) -> None:
        self._timeout = timeout

    def _request(self, url: str) -> bytes | None:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                size_header = response.headers.get("Content-Length")
                if size_header is not None and int(size_header) > MAX_DOWNLOAD_BYTES:
                    raise RegistryError(f"registry response is too large: {url}")
                value = bytes(response.read(MAX_DOWNLOAD_BYTES + 1))
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 404:
                return None
            raise RegistryError(f"registry request failed with HTTP {exc.code}: {url}") from exc
        except (OSError, ValueError) as exc:
            raise RegistryError(f"registry request failed: {url}: {exc}") from exc
        if len(value) > MAX_DOWNLOAD_BYTES:
            raise RegistryError(f"registry response is too large: {url}")
        return value

    def _json(self, url: str) -> dict[str, Any] | None:
        value = self._request(url)
        if value is None:
            return None
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise RegistryError(f"registry returned invalid JSON: {url}") from exc
        if not isinstance(parsed, dict):
            raise RegistryError(f"registry JSON must be an object: {url}")
        return parsed

    def python_release(self, project: str, version: str) -> RemoteRelease | None:
        url = (
            "https://pypi.org/pypi/"
            f"{urllib.parse.quote(project, safe='')}/"
            f"{urllib.parse.quote(version, safe='')}/json"
        )
        payload = self._json(url)
        if payload is None:
            return None
        files = payload.get("urls")
        if not isinstance(files, list):
            raise RegistryError(f"{project}=={version}: PyPI response has no files")
        artifacts: list[RemoteArtifact] = []
        for item in files:
            if not isinstance(item, dict):
                raise RegistryError(f"{project}=={version}: invalid PyPI file record")
            digests = item.get("digests")
            digest = digests.get("sha256") if isinstance(digests, dict) else None
            filename = item.get("filename")
            file_url = item.get("url")
            if (
                not isinstance(filename, str)
                or not isinstance(file_url, str)
                or not isinstance(digest, str)
            ):
                raise RegistryError(f"{project}=={version}: incomplete PyPI file record")
            artifacts.append(RemoteArtifact(filename, digest, file_url))
        return RemoteRelease(tuple(artifacts))

    def npm_release(self, package: str, version: str) -> RemoteRelease | None:
        encoded_package = urllib.parse.quote(package, safe="@")
        url = f"https://registry.npmjs.org/{encoded_package}/{urllib.parse.quote(version, safe='')}"
        payload = self._json(url)
        if payload is None:
            return None
        dist = payload.get("dist")
        if not isinstance(dist, dict):
            raise RegistryError(f"{package}@{version}: npm response has no dist")
        tarball = dist.get("tarball")
        if not isinstance(tarball, str):
            raise RegistryError(f"{package}@{version}: npm response has no tarball URL")
        filename = PurePosixPath(urllib.parse.urlsplit(tarball).path).name
        attestations = dist.get("attestations")
        provenance: RemoteProvenance | None = None
        if isinstance(attestations, dict):
            attestation_url = attestations.get("url")
            if isinstance(attestation_url, str):
                parsed_url = urllib.parse.urlsplit(attestation_url)
                if parsed_url.scheme != "https" or not parsed_url.netloc:
                    raise RegistryError(f"{package}@{version}: npm attestation URL must use HTTPS")
                attestation_payload = self._json(attestation_url)
                if attestation_payload is not None:
                    provenance = parse_npm_provenance(attestation_payload)
        return RemoteRelease(
            (RemoteArtifact(filename, None, tarball),),
            provenance=provenance,
        )

    def download(self, url: str) -> bytes:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise RegistryError(f"registry artifact URL must use HTTPS: {url}")
        value = self._request(url)
        if value is None:
            raise RegistryPending(f"registry artifact is not visible: {url}")
        return value


def _write_github_output(path: Path | None, plan: PublicationPlan) -> None:
    if path is None:
        return
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"has_files={'true' if plan.has_files else 'false'}\n")
        handle.write(f"missing_projects={','.join(plan.missing_projects)}\n")
        handle.write(f"complete_projects={','.join(plan.complete_projects)}\n")


def _write_urls(path: Path | None, urls: Sequence[str]) -> None:
    if path is None:
        return
    path.write_text("\n".join(urls) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=("Plan resumable Stackemic publication and verify exact public bytes.")
    )
    parser.add_argument("--bundle-root", type=Path, required=True)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_python = subparsers.add_parser("plan-python")
    plan_python.add_argument("--stage", choices=PYTHON_STAGES, required=True)
    plan_python.add_argument("--outdir", type=Path, required=True)
    plan_python.add_argument("--github-output", type=Path)

    verify_python = subparsers.add_parser("verify-python")
    verify_python.add_argument(
        "--stage",
        choices=PYTHON_STAGES,
        action="append",
        dest="stages",
    )
    verify_python.add_argument("--attempts", type=int, default=12)
    verify_python.add_argument("--delay", type=float, default=10.0)
    verify_python.add_argument("--urls-output", type=Path)

    plan_npm = subparsers.add_parser("plan-npm")
    plan_npm.add_argument("--outdir", type=Path, required=True)
    plan_npm.add_argument("--github-output", type=Path)

    verify_npm = subparsers.add_parser("verify-npm")
    verify_npm.add_argument("--attempts", type=int, default=12)
    verify_npm.add_argument("--delay", type=float, default=10.0)
    verify_npm.add_argument("--urls-output", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    bundle_root = args.bundle_root.resolve()
    manifest = verify_release_bundle(bundle_root)
    registry = PublicRegistryClient()
    if args.command == "plan-python":
        plan = plan_python_publication(
            manifest,
            bundle_root,
            stage=args.stage,
            registry=registry,
            outdir=args.outdir,
        )
        _write_github_output(args.github_output, plan)
        print(
            f"stage={args.stage} missing={list(plan.missing_projects)} "
            f"complete={list(plan.complete_projects)}"
        )
    elif args.command == "verify-python":
        stages = tuple(args.stages or PYTHON_STAGES)
        urls = verify_python_publication(
            manifest,
            bundle_root,
            stages=stages,
            registry=registry,
            attempts=args.attempts,
            delay=args.delay,
        )
        _write_urls(args.urls_output, urls)
        print(f"verified {len(urls)} exact PyPI artifacts")
    elif args.command == "plan-npm":
        plan = plan_npm_publication(
            manifest,
            bundle_root,
            registry=registry,
            outdir=args.outdir,
        )
        _write_github_output(args.github_output, plan)
        print(
            f"stage=npm missing={list(plan.missing_projects)} "
            f"complete={list(plan.complete_projects)}"
        )
    elif args.command == "verify-npm":
        urls = verify_npm_publication(
            manifest,
            bundle_root,
            registry=registry,
            attempts=args.attempts,
            delay=args.delay,
        )
        _write_urls(args.urls_output, urls)
        print(f"verified {len(urls)} exact npm artifacts with provenance")
    else:  # pragma: no cover
        raise AssertionError(f"unhandled command: {args.command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
