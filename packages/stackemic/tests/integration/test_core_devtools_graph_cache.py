from __future__ import annotations

import json
from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.artifacts import clear_runtime_cache, ensure_runtime_cache
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.devtools.devtools_view_cache import load_cached_devtools_view
from stackemic.tooling.testing.helpers import testing_database_for


class Item(Stack(BaseModel)):
    __tablename__ = "core_devtools_items"

    @GET("")
    def list(self) -> list[dict[str, int]]:
        return [{"id": 1}]


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _runtime_project_key(app: Stackemic) -> str:
    return app.runtime_project_ref.key


def test_runtime_cache_writes_strict_artifacts_and_runtime_topology_and_devtools_graph(
    tmp_path: Path,
    monkeypatch,
):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = Stackemic(
        "core-test-app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="core-test-app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
        runtime_instance=app,
    )

    project_key = _runtime_project_key(app)
    project_dir = get_project_cache_dir_by_key(project_key)

    artifacts_path = project_dir / "stackemic.artifacts.json"
    assert artifacts_path.exists(), "strict artifacts not written"

    strict_artifacts = _read_json(artifacts_path)
    assert strict_artifacts.get("version") == 3
    assert isinstance(strict_artifacts.get("endpoints"), dict)
    assert isinstance(strict_artifacts.get("models"), dict)
    assert isinstance(strict_artifacts.get("stacks"), dict)

    raw_topology_path = project_dir / "runtime_topology.json"
    assert raw_topology_path.exists(), "runtime topology not written"

    topology = _read_json(raw_topology_path)
    assert isinstance(topology.get("adapters"), dict)
    assert isinstance(topology.get("endpoint_exposure"), dict)
    assert topology.get("primary_adapter_output") in ("starlette", "fastapi")

    graph, cache_error = load_cached_devtools_view(project_key)
    assert graph is not None, "devtools_view.json not written or invalid"
    assert cache_error is None
    assert graph["version"] == 5
    assert isinstance(graph["endpoints"], dict)
    assert isinstance(graph["models"], dict)
    assert isinstance(graph["stacks"], dict)
    assert isinstance(graph.get("adapters"), dict)

    app_graph = app.config.to_dict()
    assert graph["app_graph"] == app_graph
    assert graph["app_graph"]["hash"] == app_graph["hash"]
    assert graph["app_graph"]["routes"] == app_graph["routes"]
    assert graph["app_graph"]["interfaces"] == app_graph["interfaces"]

    endpoints = graph["endpoints"]
    assert any("core_devtools_items" in str(e.get("path", "")) for e in endpoints.values())

    del app
    clear_runtime_cache()


def test_adapter_documents_embed_only_the_schemas_each_operation_references(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.chdir(tmp_path)

    class Book(Stack(BaseModel)):
        __tablename__ = "core_devtools_books"
        title: str

        def get(self):
            return {"ok": True}

    class Author(Stack(BaseModel)):
        __tablename__ = "core_devtools_authors"
        name: str

        def get(self):
            return {"ok": True}

    app = Stackemic(
        "core-components-app",
        stacks=[Book, Author],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Book, Author]),
    )

    ensure_runtime_cache(
        app,
        [Book, Author],
        project_key="core-components-app",
        project_root=tmp_path,
        force=True,
        runtime_instance=app,
    )

    graph, cache_error = load_cached_devtools_view(_runtime_project_key(app))
    assert cache_error is None
    operations = [
        entity
        for document in graph["adapter_documents"].values()
        for entity in document["entities"]
        if entity["kind"] == "http.operation"
    ]
    referenced = sorted(
        sorted(entity["native_contract"]["components"]["schemas"]) for entity in operations
    )
    assert referenced == [["Author"], ["Book"]]
    for entity in operations:
        assert entity["output_schema"]["components"] == entity["native_contract"]["components"]

    del app
    clear_runtime_cache()


def test_documentation_refresh_preserves_complete_view_and_etag_on_failure(tmp_path, monkeypatch):
    import os
    from dataclasses import replace

    import pytest
    from stackemic.adapters.sdk import AdapterDocumentationContribution, AdapterDocumentationError
    from stackemic.runtime.codegen.catalog.runtime_registry import (
        build_runtime_instance_id,
        load_runtime_instance,
    )
    from stackemic.runtime.devtools.devtools_view_cache import compute_devtools_etag
    from stackemic.runtime.internal import identity as runtime_identity_module
    from stackemic.tooling.testing.helpers import LifespanTestClient

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.chdir(tmp_path)
    # The in-process client binds no socket; declare the listener that registration requires.
    monkeypatch.setattr(
        runtime_identity_module,
        "_iter_process_listener_addresses",
        lambda: iter([("127.0.0.1", 9013)]),
    )
    app = Stackemic(
        "documentation-refresh",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    def refresh():
        ensure_runtime_cache(
            app,
            [Item],
            project_key=app.project_key,
            project_root=tmp_path,
            force=True,
            runtime_instance=app,
        )

    with LifespanTestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        refresh()
        key = _runtime_project_key(app)
        path = get_project_cache_dir_by_key(key) / "devtools_view.json"
        first = _read_json(path)
        assert first["version"] == 5
        first_etag = compute_devtools_etag(first)
        refresh()
        assert compute_devtools_etag(_read_json(path)) == first_etag
        assert compute_devtools_etag({**first, "generated_at": "other"}) == first_etag
        response = client.get("/_stackemic/devtools/view")
        assert response.status_code == 200, response.json()
        assert response.headers["etag"] == first_etag
        signal = load_runtime_instance(key, build_runtime_instance_id(key, os.getpid()))
        assert signal["artifacts_etag"] == first_etag
        assert (
            client.get(
                "/_stackemic/devtools/view", headers={"If-None-Match": first_etag}
            ).status_code
            == 304
        )

        output_name = app.primary_adapter_name
        output = app.outputs[output_name]
        original = output.documentation

        def changed(context):
            result = original.project(context)
            return replace(
                result, document={**result.document, "description": "Changed public description."}
            )

        app.outputs[output_name] = replace(
            output, documentation=AdapterDocumentationContribution(changed)
        )
        refresh()
        changed_etag = compute_devtools_etag(_read_json(path))
        assert changed_etag != first_etag
        assert client.get("/_stackemic/devtools/view").headers["etag"] == changed_etag
        previous = path.read_bytes()

        def broken(context):
            raise RuntimeError("private native failure")

        app.outputs[output_name] = replace(
            output, documentation=AdapterDocumentationContribution(broken)
        )
        with pytest.raises(
            RuntimeError, match="ADAPTER_DOCUMENTATION_PROJECTION_FAILED"
        ) as failure:
            refresh()
        assert isinstance(failure.value.__cause__, AdapterDocumentationError)
        assert path.read_bytes() == previous
        signal = load_runtime_instance(key, build_runtime_instance_id(key, os.getpid()))
        assert signal["artifacts_etag"] == changed_etag
        failed_response = client.get("/_stackemic/devtools/view?fresh=1")
        assert failed_response.status_code == 503
        assert failed_response.json()["detail"]["code"] == "runtime_artifact_refresh_failed"
        assert path.read_bytes() == previous

        def malformed(context):
            result = original.project(context)
            return replace(result, document={**result.document, "title": object()})

        app.outputs[output_name] = replace(
            output, documentation=AdapterDocumentationContribution(malformed)
        )
        with pytest.raises(RuntimeError, match="ADAPTER_DOCUMENTATION_INVALID"):
            refresh()
        assert path.read_bytes() == previous
        assert (
            load_runtime_instance(key, build_runtime_instance_id(key, os.getpid()))[
                "artifacts_etag"
            ]
            == changed_etag
        )
        app.outputs[output_name] = output
    clear_runtime_cache()


def test_runtime_cache_with_multi_adapter_writes_all_artifacts(
    tmp_path: Path,
    monkeypatch,
):
    from stackemic.adapters.starlette import StarletteAdapter

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = Stackemic(
        "multi-adapter-app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
        adapters=[StarletteAdapter()],
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="multi-adapter-app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
        runtime_instance=app,
    )

    project_key = _runtime_project_key(app)
    project_dir = get_project_cache_dir_by_key(project_key)

    artifacts_path = project_dir / "stackemic.artifacts.json"
    assert artifacts_path.exists()

    topology_path = project_dir / "runtime_topology.json"
    assert topology_path.exists()

    graph, cache_error = load_cached_devtools_view(project_key)
    assert graph is not None
    assert cache_error is None

    topology = _read_json(topology_path)
    adapters = topology.get("adapters", {})
    assert len(adapters) >= 1

    del app
    clear_runtime_cache()


def test_starlette_serves_cached_graph_with_conditional_get(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "1")
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = Stackemic(
        "conditional-get-test",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="conditional-get-test",
        project_root=tmp_path,
        base_url="/api",
        force=True,
        runtime_instance=app,
    )

    from stackemic.runtime.devtools.devtools_view_cache import compute_devtools_etag

    graph, cache_error = load_cached_devtools_view(_runtime_project_key(app))
    assert graph is not None
    assert cache_error is None
    etag = compute_devtools_etag(graph)

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/devtools/view")

    assert response.status_code == 200
    body = response.json()
    assert body.get("version") == 5
    assert "ETag" in response.headers
    assert response.headers["ETag"] == etag
    assert "Cache-Control" in response.headers

    with TestClient(app.app, base_url="http://127.0.0.1:9013") as client:
        response_304 = client.get(
            "/_stackemic/devtools/view",
            headers={"If-None-Match": etag},
        )

    assert response_304.status_code == 304

    del app
    clear_runtime_cache()


def test_fastapi_serves_cached_graph_with_conditional_get(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "1")
    from stackemic.adapters.fastapi import FastAPIAdapter
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)
    monkeypatch.chdir(tmp_path)

    app = Stackemic(
        "fastapi-conditional-get",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
        adapters=[FastAPIAdapter()],
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="fastapi-conditional-get",
        project_root=tmp_path,
        base_url="/api",
        force=True,
        runtime_instance=app,
    )

    from stackemic.runtime.devtools.devtools_view_cache import compute_devtools_etag

    graph, cache_error = load_cached_devtools_view(_runtime_project_key(app))
    assert graph is not None
    assert cache_error is None
    etag = compute_devtools_etag(graph)

    fastapi_app = app.outputs.get("fastapi")
    assert fastapi_app is not None

    with TestClient(fastapi_app.target, base_url="http://127.0.0.1:9014") as client:
        response = client.get("/_stackemic/devtools/view")

    assert response.status_code == 200
    body = response.json()
    assert body.get("version") == 5
    assert "ETag" in response.headers
    assert response.headers["ETag"] == etag
    assert "Cache-Control" in response.headers

    with TestClient(fastapi_app.target, base_url="http://127.0.0.1:9014") as client:
        response_304 = client.get(
            "/_stackemic/devtools/view",
            headers={"If-None-Match": etag},
        )

    assert response_304.status_code == 304

    del app
    clear_runtime_cache()


def test_runtime_cache_skips_devtools_graph_without_runtime_instance(
    tmp_path: Path,
    monkeypatch,
):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_MANIFEST", raising=False)

    ensure_runtime_cache(
        Stack,
        [Item],
        project_key="no-instance-app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref

    ref = build_runtime_project_ref(project_key="no-instance-app", project_root=tmp_path)
    graph, cache_error = load_cached_devtools_view(ref.key)
    assert graph is None, "devtools graph must not exist without runtime_instance"
    assert cache_error == "artifact_cache_missing"
