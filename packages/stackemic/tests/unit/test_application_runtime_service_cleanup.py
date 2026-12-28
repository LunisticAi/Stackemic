from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from stackemic.runtime.application_service import app_registry, service
from stackemic.runtime.application_service.service import _remove_owned_service_info
from stackemic.runtime.serve.lifecycle import RuntimeLifecycle


def test_service_removes_only_its_own_generation_metadata(tmp_path: Path) -> None:
    info = tmp_path / "service.json"
    info.write_text(json.dumps({"runtime_id": "current"}), encoding="utf-8")
    info.chmod(0o600)

    _remove_owned_service_info(info, "old")

    assert info.exists()
    _remove_owned_service_info(info, "current")
    assert not info.exists()


def test_service_cleanup_preserves_malformed_metadata(tmp_path: Path) -> None:
    info = tmp_path / "service.json"
    info.write_text("not-json", encoding="utf-8")
    info.chmod(0o600)

    _remove_owned_service_info(info, "current")

    assert info.read_text(encoding="utf-8") == "not-json"


def test_service_holds_maintenance_lease_during_app_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeLease:
        active = True

        def release(self) -> None:
            self.active = False

    class FakeLock:
        def acquire(self, *, timeout_seconds: float = 0.0) -> bool:
            return True

        def release(self) -> None:
            pass

    lease = FakeLease()
    observed: list[bool] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service, "runtime_home", lambda _app_name: tmp_path)
    monkeypatch.setattr(service, "acquire_maintenance_lease", lambda *_args, **_kwargs: lease)
    monkeypatch.setattr(service, "ServiceLock", lambda _path: FakeLock())

    def resolve(_app_name: str) -> object:
        observed.append(lease.active)
        raise RuntimeError("resolution failed")

    monkeypatch.setattr(app_registry, "resolve_app", resolve)

    assert service.main(["--app", "shop", "--startup-attempt", str(uuid4())]) == 1
    assert observed == [True]


def test_service_releases_maintenance_lease_on_startup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeLease:
        active = True

        def release(self) -> None:
            self.active = False

    class FakeLock:
        released = False

        def acquire(self, *, timeout_seconds: float = 0.0) -> bool:
            return True

        def release(self) -> None:
            self.released = True

    lease = FakeLease()
    lock = FakeLock()
    observed: list[bool] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service, "runtime_home", lambda _app_name: tmp_path)
    monkeypatch.setattr(service, "acquire_maintenance_lease", lambda *_args, **_kwargs: lease)
    monkeypatch.setattr(service, "ServiceLock", lambda _path: lock)
    monkeypatch.setattr(
        app_registry,
        "resolve_app",
        lambda _app_name: SimpleNamespace(name="shop", app=object(), _lifecycle=RuntimeLifecycle()),
    )

    def bind(_home: Path) -> object:
        observed.append(lease.active)
        raise RuntimeError("endpoint failed")

    monkeypatch.setattr(service, "bind_runtime_endpoint", bind)

    assert service.main(["--app", "shop", "--startup-attempt", str(uuid4())]) == 1
    assert observed == [True]
    assert lease.active is False
    assert lock.released is True


def test_service_waits_for_transient_observation_lock(tmp_path, monkeypatch):
    from stackemic.databases import file_lock
    from stackemic.runtime.application_service.service_lock import ServiceLock

    monkeypatch.chdir(tmp_path)
    for name in service.APPLICATION_CONTEXT_ENVIRONMENT_KEYS:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "runtime"
    observer = ServiceLock(home / "service.lock")
    assert observer.acquire()
    attempted = threading.Event()
    released = threading.Event()
    resolved = []
    original_try_lock = file_lock._try_lock

    def try_lock(descriptor):
        acquired = original_try_lock(descriptor)
        if not acquired:
            attempted.set()
            assert released.wait(5)
        return acquired

    monkeypatch.setattr(file_lock, "_try_lock", try_lock)
    monkeypatch.setattr(service, "runtime_home", lambda _name: home)
    monkeypatch.setattr(
        service,
        "acquire_maintenance_lease",
        lambda *_args, **_kwargs: SimpleNamespace(release=lambda: None),
    )

    def resolve(name):
        resolved.append(name)
        raise RuntimeError("stop after proving startup acquired the service lock")

    monkeypatch.setattr(app_registry, "resolve_app", resolve)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(service.main, ["--app", "shop", "--startup-attempt", str(uuid4())])
        try:
            assert attempted.wait(5)
        finally:
            observer.release()
            released.set()
        assert future.result(timeout=5) == 1
    assert resolved == ["shop"]
