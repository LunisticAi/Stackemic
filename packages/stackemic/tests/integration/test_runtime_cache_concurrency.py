from __future__ import annotations

import threading
from pathlib import Path

from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.artifacts import cache as runtime_cache_mod
from stackemic.runtime.codegen.artifacts import clear_runtime_cache, ensure_runtime_cache
from stackemic.runtime.codegen.artifacts.state import is_cache_entry_pending
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.tooling.testing.helpers import testing_database_for


def _project_dir(app_name: str, project_root: Path) -> Path:
    return get_project_cache_dir_by_key(
        build_runtime_project_ref(project_key=app_name, project_root=project_root).key
    )


def test_runtime_cache_concurrency(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

    class Item(Stack(BaseModel)):
        __tablename__ = "concurrent_items"

        def get(self):
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    clear_runtime_cache()

    real_build_router_payload = runtime_cache_mod.build_router_payload
    real_build_openapi_payload = runtime_cache_mod.build_openapi_payload

    counters = {"router": 0, "openapi": 0}
    counter_lock = threading.Lock()
    barrier = threading.Barrier(5)

    def _counted_build_router_payload(*args, **kwargs):
        with counter_lock:
            counters["router"] += 1
        return real_build_router_payload(*args, **kwargs)

    def _counted_build_openapi_payload(*args, **kwargs):
        with counter_lock:
            counters["openapi"] += 1
        return real_build_openapi_payload(*args, **kwargs)

    monkeypatch.setattr(runtime_cache_mod, "build_router_payload", _counted_build_router_payload)
    monkeypatch.setattr(runtime_cache_mod, "build_openapi_payload", _counted_build_openapi_payload)

    errors: list[BaseException] = []

    def _run() -> None:
        try:
            barrier.wait()
            ensure_runtime_cache(
                app,
                [Item],
                project_key="app",
                project_root=tmp_path,
                base_url="/api",
                force=False,
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_run) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert counters["router"] == 1
    assert counters["openapi"] == 1

    project_dir = _project_dir("app", tmp_path)
    meta = _read_meta(project_dir / "meta.json")
    assert (
        meta.get("project_key")
        == build_runtime_project_ref(project_key="app", project_root=tmp_path).key
    )


def test_clear_during_generation_does_not_release_new_generation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

    class Item(Stack(BaseModel)):
        __tablename__ = "clear_concurrent_items"

        def get(self):
            return {"ok": True}

    app = Stackemic(
        "clear-concurrent-app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )
    clear_runtime_cache()

    first_started = threading.Event()
    second_started = threading.Event()
    release_first = threading.Event()
    release_second = threading.Event()
    write_count = 0
    write_lock = threading.Lock()
    real_write_artifacts = runtime_cache_mod.write_artifacts

    def _blocked_write(*args, **kwargs):
        nonlocal write_count
        with write_lock:
            write_count += 1
            current = write_count
        if current == 1:
            first_started.set()
            assert release_first.wait(timeout=5)
        elif current == 2:
            second_started.set()
            assert release_second.wait(timeout=5)
        return real_write_artifacts(*args, **kwargs)

    monkeypatch.setattr(runtime_cache_mod, "write_artifacts", _blocked_write)
    errors: list[BaseException] = []

    def _generate() -> None:
        try:
            ensure_runtime_cache(
                app,
                [Item],
                project_key="clear-concurrent-app",
                project_root=tmp_path,
                base_url="/api",
                force=True,
            )
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=_generate)
    first.start()
    assert first_started.wait(timeout=5)

    clear_runtime_cache()
    second = threading.Thread(target=_generate)
    second.start()
    assert second_started.wait(timeout=5)

    runtime_ref = build_runtime_project_ref(
        project_key="clear-concurrent-app",
        project_root=tmp_path,
    )
    cache_key = (
        runtime_ref.key,
        frozenset({runtime_cache_mod.model_id(Item)}),
        "/api",
    )

    release_first.set()
    first.join(timeout=5)
    assert not first.is_alive()
    assert is_cache_entry_pending(cache_key) is True

    release_second.set()
    second.join(timeout=5)
    assert not second.is_alive()
    assert not errors
    assert is_cache_entry_pending(cache_key) is False


def _read_meta(path: Path) -> dict:
    if not path.exists():
        return {}
    return __import__("json").loads(path.read_text(encoding="utf-8"))
