from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pytest

from tools.release_bundle import NPM_PROJECTS
from tools.release_registry import (
    PUBLICATION_STAGES,
    RegistryError,
    RegistryPending,
    RemoteArtifact,
    RemoteProvenance,
    RemoteRelease,
    plan_npm_publication,
    plan_python_publication,
    verify_npm_publication,
    verify_python_publication,
)


class FakeRegistry:
    def __init__(self) -> None:
        self.python: dict[str, list[RemoteRelease | None]] = defaultdict(list)
        self.npm: dict[str, list[RemoteRelease | None]] = defaultdict(list)
        self.bytes: dict[str, bytes] = {}
        self.python_calls: dict[str, int] = defaultdict(int)
        self.npm_calls: dict[str, int] = defaultdict(int)
        self.npm_order: list[str] = []

    def python_release(self, project: str, version: str) -> RemoteRelease | None:
        del version
        call = self.python_calls[project]
        self.python_calls[project] += 1
        values = self.python[project]
        return values[min(call, len(values) - 1)] if values else None

    def npm_release(self, package: str, version: str) -> RemoteRelease | None:
        del version
        self.npm_order.append(package)
        call = self.npm_calls[package]
        self.npm_calls[package] += 1
        values = self.npm[package]
        return values[min(call, len(values) - 1)] if values else None

    def download(self, url: str) -> bytes:
        return self.bytes[url]


def _manifest(root: Path) -> dict:
    artifacts = []
    for project, stage in (
        ("stackemic-auth", "foundation"),
        ("stackemic-caching", "foundation"),
        ("stackemic", "core"),
        ("stackemic-cli", "optional"),
    ):
        for suffix, kind in (
            ("py3-none-any.whl", "wheel"),
            ("tar.gz", "sdist"),
        ):
            filename = f"{project.replace('-', '_')}-0.3.0-{suffix}"
            if kind == "sdist":
                filename = f"{project.replace('-', '_')}-0.3.0.tar.gz"
            content = f"{project}:{kind}".encode()
            path = root / "python" / filename
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
            import hashlib

            artifacts.append(
                {
                    "ecosystem": "python",
                    "project": project,
                    "version": "0.3.0",
                    "stage": stage,
                    "kind": kind,
                    "path": f"python/{filename}",
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "size": len(content),
                }
            )
    import hashlib

    for project in NPM_PROJECTS:
        content = project.encode()
        filename = f"{project.removeprefix('@').replace('/', '-')}-0.3.0.tgz"
        npm = root / "npm" / filename
        npm.parent.mkdir(exist_ok=True)
        npm.write_bytes(content)
        artifacts.append(
            {
                "ecosystem": "npm",
                "project": project,
                "version": "0.3.0",
                "stage": "npm",
                "kind": "tarball",
                "path": f"npm/{filename}",
                "sha256": hashlib.sha256(content).hexdigest(),
                "size": len(content),
            }
        )
    manifest = {
        "schema_version": 1,
        "release": {
            "version": "0.3.0",
            "tag": "v0.3.0",
            "commit": "a" * 40,
            "repository": "LunisticAi/Stackemic",
        },
        "artifacts": artifacts,
    }
    (root / "release-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def _remote_release(
    registry: FakeRegistry,
    root: Path,
    entries: list[dict],
    *,
    provenance: RemoteProvenance | None = None,
) -> RemoteRelease:
    remote = []
    for entry in entries:
        url = f"https://registry.invalid/{entry['path']}"
        content = (root / entry["path"]).read_bytes()
        registry.bytes[url] = content
        remote.append(
            RemoteArtifact(
                filename=Path(entry["path"]).name,
                sha256=entry["sha256"],
                url=url,
            )
        )
    return RemoteRelease(tuple(remote), provenance=provenance)


def _release_provenance(
    *,
    workflow: str = ".github/workflows/release.yml",
) -> RemoteProvenance:
    return RemoteProvenance(
        repository="https://github.com/LunisticAi/Stackemic",
        workflow=workflow,
        ref="refs/tags/v0.3.0",
        commit="a" * 40,
    )


def test_python_publication_plan_resumes_completed_packages(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    registry = FakeRegistry()
    auth = [
        artifact
        for artifact in manifest["artifacts"]
        if artifact.get("project") == "stackemic-auth"
    ]
    registry.python["stackemic-auth"] = [_remote_release(registry, tmp_path, auth)]
    outdir = tmp_path / "publish"

    plan = plan_python_publication(
        manifest,
        tmp_path,
        stage="foundation",
        registry=registry,
        outdir=outdir,
    )

    assert plan.missing_projects == ("stackemic-caching",)
    assert plan.complete_projects == ("stackemic-auth",)
    assert {path.name for path in outdir.iterdir()} == {
        "stackemic_caching-0.3.0-py3-none-any.whl",
        "stackemic_caching-0.3.0.tar.gz",
    }
    assert PUBLICATION_STAGES == ("foundation", "core", "optional", "npm")


def test_python_publication_resumes_partial_registry_state_by_exact_filename(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path)
    registry = FakeRegistry()
    auth = [
        artifact
        for artifact in manifest["artifacts"]
        if artifact.get("project") == "stackemic-auth"
    ]
    registry.python["stackemic-auth"] = [_remote_release(registry, tmp_path, auth[:1])]
    plan = plan_python_publication(
        manifest,
        tmp_path,
        stage="foundation",
        registry=registry,
        outdir=tmp_path / "partial",
    )

    assert plan.missing_projects == ("stackemic-auth", "stackemic-caching")
    assert plan.complete_projects == ()
    assert {path.name for path in (tmp_path / "partial").iterdir()} == {
        Path(auth[1]["path"]).name,
        "stackemic_caching-0.3.0-py3-none-any.whl",
        "stackemic_caching-0.3.0.tar.gz",
    }


def test_python_publication_rejects_mismatched_registry_bytes(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path)
    registry = FakeRegistry()
    auth = [
        artifact
        for artifact in manifest["artifacts"]
        if artifact.get("project") == "stackemic-auth"
    ]
    bad = _remote_release(registry, tmp_path, auth)
    bad_artifact = bad.artifacts[0]
    registry.python["stackemic-auth"] = [
        RemoteRelease(
            (
                RemoteArtifact(
                    bad_artifact.filename,
                    "0" * 64,
                    bad_artifact.url,
                ),
                *bad.artifacts[1:],
            )
        )
    ]
    registry.python_calls.clear()
    with pytest.raises(RegistryError, match="digest mismatch"):
        plan_python_publication(
            manifest,
            tmp_path,
            stage="foundation",
            registry=registry,
            outdir=tmp_path / "mismatch",
        )


def test_python_verification_retries_registry_propagation_and_exact_bytes(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path)
    registry = FakeRegistry()
    entries = [
        artifact for artifact in manifest["artifacts"] if artifact.get("project") == "stackemic"
    ]
    registry.python["stackemic"] = [
        None,
        None,
        _remote_release(registry, tmp_path, entries),
    ]

    urls = verify_python_publication(
        manifest,
        tmp_path,
        stages=("core",),
        registry=registry,
        attempts=3,
        delay=0,
        sleeper=lambda _: None,
    )

    assert registry.python_calls["stackemic"] == 3
    assert len(urls) == 2

    registry.bytes[urls[0]] = b"tampered"
    registry.python["stackemic"] = [registry.python["stackemic"][-1]]
    registry.python_calls.clear()
    with pytest.raises(RegistryError, match="downloaded bytes"):
        verify_python_publication(
            manifest,
            tmp_path,
            stages=("core",),
            registry=registry,
            attempts=1,
            delay=0,
            sleeper=lambda _: None,
        )


def test_npm_plan_and_verification_require_exact_bytes_and_provenance(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path)
    registry = FakeRegistry()
    plan = plan_npm_publication(
        manifest,
        tmp_path,
        registry=registry,
        outdir=tmp_path / "npm-publish",
    )
    assert plan.missing_projects == NPM_PROJECTS
    assert registry.npm_order == list(NPM_PROJECTS)

    entries = {
        project: [
            artifact for artifact in manifest["artifacts"] if artifact.get("project") == project
        ]
        for project in NPM_PROJECTS
    }
    registry.npm["@lunisticai/stackemic"] = [
        _remote_release(registry, tmp_path, entries["@lunisticai/stackemic"])
    ]
    registry.npm_calls.clear()
    with pytest.raises(RegistryPending, match="no provenance attestation"):
        plan_npm_publication(
            manifest,
            tmp_path,
            registry=registry,
            outdir=tmp_path / "npm-provenance-missing",
        )

    registry.npm["@lunisticai/stackemic"] = [
        _remote_release(
            registry,
            tmp_path,
            entries["@lunisticai/stackemic"],
            provenance=_release_provenance(),
        )
    ]
    registry.npm_calls.clear()
    registry.npm_order.clear()
    resumed_plan = plan_npm_publication(
        manifest,
        tmp_path,
        registry=registry,
        outdir=tmp_path / "npm-provenance-pending",
    )
    assert resumed_plan.missing_projects == tuple(
        project for project in NPM_PROJECTS if project != "@lunisticai/stackemic"
    )
    assert resumed_plan.complete_projects == ("@lunisticai/stackemic",)
    assert registry.npm_order == list(NPM_PROJECTS)
    assert sorted(path.name for path in (tmp_path / "npm-provenance-pending").iterdir()) == sorted(
        f"{project.removeprefix('@').replace('/', '-')}-0.3.0.tgz"
        for project in NPM_PROJECTS
        if project != "@lunisticai/stackemic"
    )

    registry.npm["@lunisticai/stackemic"] = [
        _remote_release(registry, tmp_path, entries["@lunisticai/stackemic"]),
        _remote_release(registry, tmp_path, entries["@lunisticai/stackemic"]),
        _remote_release(
            registry,
            tmp_path,
            entries["@lunisticai/stackemic"],
            provenance=_release_provenance(),
        ),
    ]
    for project in NPM_PROJECTS:
        registry.npm[project] = [
            _remote_release(registry, tmp_path, entries[project]),
            _remote_release(registry, tmp_path, entries[project]),
            _remote_release(
                registry,
                tmp_path,
                entries[project],
                provenance=_release_provenance(),
            ),
        ]
    registry.npm_calls.clear()
    registry.npm_order.clear()
    urls = verify_npm_publication(
        manifest,
        tmp_path,
        registry=registry,
        attempts=3,
        delay=0,
        sleeper=lambda _: None,
        require_provenance=True,
    )
    assert all(registry.npm_calls[project] == 3 for project in NPM_PROJECTS)
    assert registry.npm_order == [project for project in NPM_PROJECTS for _ in range(3)]
    assert len(urls) == len(NPM_PROJECTS)

    registry.npm["@lunisticai/stackemic"] = [
        _remote_release(registry, tmp_path, entries["@lunisticai/stackemic"])
    ]
    registry.npm["@lunisticai/stackemic-devtools"] = [
        _remote_release(registry, tmp_path, entries["@lunisticai/stackemic-devtools"])
    ]
    registry.bytes[urls[1]] = b"tampered"
    registry.npm_calls.clear()
    with pytest.raises(RegistryError, match="downloaded bytes digest mismatch"):
        verify_npm_publication(
            manifest,
            tmp_path,
            registry=registry,
            attempts=1,
            delay=0,
            sleeper=lambda _: None,
            require_provenance=False,
        )

    registry.npm["@lunisticai/stackemic"] = [
        _remote_release(
            registry,
            tmp_path,
            entries["@lunisticai/stackemic"],
            provenance=_release_provenance(workflow=".github/workflows/other.yml"),
        )
    ]
    registry.npm["@lunisticai/stackemic-devtools"] = [
        _remote_release(
            registry,
            tmp_path,
            entries["@lunisticai/stackemic-devtools"],
            provenance=_release_provenance(),
        )
    ]
    registry.npm_calls.clear()
    with pytest.raises(RegistryError, match="provenance identity mismatch"):
        verify_npm_publication(
            manifest,
            tmp_path,
            registry=registry,
            attempts=1,
            delay=0,
            sleeper=lambda _: None,
            require_provenance=True,
        )
