from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from stackemic.adapters.sdk.internal_surface.artifacts import (
    ArtifactDependencies,
    artifacts_surface_response,
    compute_etag,
    devtools_view_surface_response,
)


def _request(*, etag: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        headers={"if-none-match": etag},
        query_params={},
        scope={"state": {}},
    )


def _dependencies(
    tmp_path: Path,
    *,
    view: tuple[dict | None, str | None] = (None, "artifact_cache_missing"),
    failures: list[str] | None = None,
) -> ArtifactDependencies:
    runtime = SimpleNamespace(runtime_project_ref=SimpleNamespace(key="project"))
    return ArtifactDependencies(
        ensure_runtime_registration=lambda _request: True,
        stackemic_instance=lambda _request: runtime,
        get_project_cache_dir_by_key=lambda _key: tmp_path,
        build_runtime_instance_id=lambda key, pid: f"{key}-{pid}",
        touch_runtime_instance=lambda **_kwargs: None,
        getpid=lambda: 123,
        emit_internal_failure=(
            None if failures is None else lambda _request, code, _exc: failures.append(str(code))
        ),
        load_devtools_view_handler=lambda _key: view,
    )


def test_artifact_surface_applies_shared_etag_and_conditional_get(tmp_path: Path) -> None:
    payload = {"version": 3, "models": {}}
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients" / "default.artifacts.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    index = {
        "version": 1,
        "default": "default",
        "clients": {"default": "clients/default.artifacts.json"},
    }
    (tmp_path / "clients.json").write_text(json.dumps(index), encoding="utf-8")
    etag = compute_etag(payload)
    deps = _dependencies(tmp_path)

    response = artifacts_surface_response(_request(), deps)
    not_modified = artifacts_surface_response(_request(etag=etag), deps)

    assert response.status == 200
    assert response.payload == {**payload, "etag": etag}
    assert response.headers == {"Cache-Control": "no-store, max-age=0", "ETag": etag}
    assert not_modified.status == 304
    assert not_modified.payload == {}


def test_devtools_surface_uses_shared_error_classification(tmp_path: Path) -> None:
    failures: list[str] = []
    deps = _dependencies(
        tmp_path,
        view=(None, "artifact_cache_invalid_json"),
        failures=failures,
    )

    response = devtools_view_surface_response(_request(), deps)

    assert response.status == 503
    assert response.payload == {
        "error": "artifacts_unavailable",
        "code": "artifact_cache_invalid_json",
    }
    assert failures == ["artifact_cache_invalid_json"]


def test_devtools_surface_applies_shared_etag_and_conditional_get(tmp_path: Path) -> None:
    graph = {
        "version": 5,
        "models": {},
        "stacks": {},
        "endpoints": {},
        "app_graph": {},
    }
    etag = compute_etag(graph)
    deps = _dependencies(tmp_path, view=(graph, None))

    response = devtools_view_surface_response(_request(etag=etag), deps)

    assert response.status == 304
    assert response.payload == {}
    assert response.headers["ETag"] == etag
