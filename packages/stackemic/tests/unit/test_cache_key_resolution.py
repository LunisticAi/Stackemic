from __future__ import annotations

import json
import os
from pathlib import Path

from stackemic.runtime.codegen.catalog.cache import (
    cache_project_json_by_key,
    existing_project_cache_dir_by_key,
    get_project_cache_dir_by_key,
    load_project_meta_by_key,
)
from stackemic.runtime.codegen.catalog.projects import listProjects
from stackemic.tooling.analysis.config import AnalyzerConfig
from stackemic.tooling.analysis.metadata_resolver import MetadataResolver
from stackemic.tooling.analysis.metadata_worker import _collect_artifacts


def test_runtime_cache_dir_is_key_stable(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    project_key = "my-runtime-project"
    first = get_project_cache_dir_by_key(project_key)
    second = get_project_cache_dir_by_key(project_key)
    assert first == second
    assert first.name == project_key


def test_runtime_meta_includes_runtime_source_and_project_key(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    project_root = tmp_path / "workspace"
    project_root.mkdir(parents=True, exist_ok=True)

    payload = {"version": 2, "endpoints": {}}
    out = cache_project_json_by_key(
        "runtime-app-key",
        "stackemic.artifacts",
        payload,
        source="runtime",
        project_root=project_root,
    )
    assert out.exists()

    meta = load_project_meta_by_key(
        "runtime-app-key",
        source="runtime",
        project_root=project_root,
    )
    assert meta["source"] == "runtime"
    assert meta["project_key"] == "runtime-app-key"
    assert "key" not in meta
    assert meta["project_root"] == str(project_root.resolve())

    meta_path = get_project_cache_dir_by_key("runtime-app-key") / "meta.json"
    disk = json.loads(meta_path.read_text(encoding="utf-8"))
    assert disk["source"] == "runtime"
    assert disk["project_key"] == "runtime-app-key"


def test_runtime_cache_json_writes_use_unique_temp_files(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    sources: list[str] = []
    original_replace = os.replace

    def recording_replace(src, dst):
        sources.append(str(src))
        return original_replace(src, dst)

    monkeypatch.setattr(os, "replace", recording_replace)

    cache_project_json_by_key("runtime-app-key", "models", {"version": 1})
    cache_project_json_by_key("runtime-app-key", "models", {"version": 2})

    assert len(sources) == 4  # payload + meta for each write
    assert len(set(sources)) == len(sources)


def test_runtime_cache_meta_lookup_does_not_create_directories(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_dir = tmp_path / "missing-cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_dir))

    meta = load_project_meta_by_key("missing")

    assert meta["project_key"] == "missing"
    assert not cache_dir.exists()


def test_analyzer_cache_lookup_does_not_create_directories(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_dir = tmp_path / "missing-cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_dir))

    result = MetadataResolver(
        AnalyzerConfig(project_root=tmp_path),
    ).resolve()

    assert result.status == "unavailable"
    assert not cache_dir.exists()


def test_project_listing_does_not_create_directories(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_dir = tmp_path / "missing-cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_dir))

    assert listProjects() == []
    assert not cache_dir.exists()


def test_metadata_worker_cache_lookup_does_not_create_directories(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_dir = tmp_path / "missing-cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_dir))

    artifacts = _collect_artifacts(tmp_path, "app", None)

    assert artifacts
    assert all(payload == {} for payload in artifacts.values())
    assert not cache_dir.exists()


def test_implicit_cache_probe_ignores_permission_denied(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_dir = tmp_path / "unreadable-cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_dir))
    original_is_dir = Path.is_dir

    def denied_is_dir(path: Path) -> bool:
        if path == cache_dir / "projects" / "missing":
            raise PermissionError("denied")
        return original_is_dir(path)

    monkeypatch.setattr(Path, "is_dir", denied_is_dir)

    assert existing_project_cache_dir_by_key("missing") is None


def test_implicit_cache_listing_ignores_permission_denied(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_dir = tmp_path / "unreadable-cache"
    projects_dir = cache_dir / "projects"
    projects_dir.mkdir(parents=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_dir))
    original_iterdir = Path.iterdir

    def denied_iterdir(path: Path):
        if path == projects_dir:
            raise PermissionError("denied")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", denied_iterdir)

    result = MetadataResolver(
        AnalyzerConfig(project_root=tmp_path),
    ).resolve()

    assert result.status == "unavailable"
