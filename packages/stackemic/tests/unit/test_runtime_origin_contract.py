from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.internal import devtools as runtime_tools
from stackemic.runtime.internal import identity as runtime_identity_module
from stackemic.runtime.internal import installed_runtime
from stackemic.tooling.testing.helpers import testing_database_for


class Item(Stack(BaseModel)):
    __tablename__ = "runtime_origin_contract_items"

    def list(self):
        return []


def test_runtime_origin_must_be_explicit_and_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(runtime_identity_module, "detect_process_loopback_origin", lambda: None)
    _listeners(monkeypatch, ("127.0.0.1", 8000))
    app = Stackemic(
        "runtime-origin-contract",
        stacks=[Item],
        database=testing_database_for([Item]),
        project_root=tmp_path,
        runtime_origin="http://0.0.0.0:8000",
        runtime_tools="dev",
    )
    assert runtime_tools.register_runtime_instance(app) is False

    app.runtime_origin = "http://127.0.0.1:8000"
    assert runtime_tools.register_runtime_instance(app) is True


def test_runtime_origin_invalid_explicit_value_falls_back_to_detected_loopback(monkeypatch) -> None:
    monkeypatch.setattr(
        runtime_identity_module,
        "detect_process_loopback_origin",
        lambda: "http://127.0.0.1:8765",
    )

    resolved = runtime_identity_module.resolve_runtime_origin(
        "http://0.0.0.0:8000",
        env={},
    )

    assert resolved == "http://127.0.0.1:8765"


def test_runtime_registry_no_longer_uses_process_listener_discovery() -> None:
    text = Path(
        "packages/stackemic/src/stackemic/runtime/codegen/catalog/runtime_registry.py"
    ).read_text(encoding="utf-8")
    assert "detect_process_loopback_origin" not in text
    assert "_iter_process_listener_addresses" not in text
    assert "psutil" not in text
    assert "lsof" not in text


def test_runtime_origin_detects_loopback_listener_via_lsof_fallback(monkeypatch) -> None:
    fake_psutil = SimpleNamespace(
        Process=lambda pid: SimpleNamespace(
            net_connections=lambda kind="inet": (_ for _ in ()).throw(RuntimeError("blocked"))
        )
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    monkeypatch.setattr(
        runtime_identity_module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="Python 123 user 10u IPv4 0x0 TCP 127.0.0.1:8765 (LISTEN)\n",
        ),
    )

    assert runtime_identity_module.detect_process_loopback_origin() == "http://127.0.0.1:8765"


def _listeners(monkeypatch, *addresses: tuple[str, int]) -> None:
    monkeypatch.setattr(
        runtime_identity_module,
        "_iter_process_listener_addresses",
        lambda: iter(addresses),
    )


def test_process_listens_on_origin_matches_the_bound_port_and_host(monkeypatch) -> None:
    listens = runtime_identity_module.process_listens_on_origin

    _listeners(monkeypatch, ("127.0.0.1", 8000))
    assert listens("http://127.0.0.1:8000") is True
    assert listens("http://localhost:8000") is True
    assert listens("http://127.0.0.1:8001") is False
    assert listens("http://[::1]:8000") is False

    _listeners(monkeypatch, ("::1", 8000))
    assert listens("http://[::1]:8000") is True
    assert listens("http://localhost:8000") is True

    _listeners(monkeypatch, ("0.0.0.0", 8000))
    assert listens("http://127.0.0.1:8000") is True

    _listeners(monkeypatch, ("::", 8000))
    assert listens("http://127.0.0.1:8000") is True
    assert listens("http://[::1]:8000") is True

    _listeners(monkeypatch, ("192.168.0.4", 8000))
    assert listens("http://127.0.0.1:8000") is False


def test_process_listens_on_origin_rejects_invalid_origins_and_no_listener(monkeypatch) -> None:
    listens = runtime_identity_module.process_listens_on_origin

    _listeners(monkeypatch)
    assert listens("http://127.0.0.1:8000") is False

    _listeners(monkeypatch, ("127.0.0.1", 8000))
    assert listens("") is False
    assert listens("http://0.0.0.0:8000") is False
    assert listens("not an origin") is False


def test_runtime_registration_requires_a_listener_on_the_origin(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    app = Stackemic(
        "runtime-origin-unbound",
        stacks=[Item],
        database=testing_database_for([Item]),
        project_root=tmp_path,
        runtime_origin="http://127.0.0.1:8000",
        runtime_tools="dev",
    )
    _listeners(monkeypatch)
    assert runtime_tools.register_runtime_instance(app) is False
    assert _registered_origins(app.name) == []

    _listeners(monkeypatch, ("127.0.0.1", 8001))
    assert runtime_tools.register_runtime_instance(app) is False
    assert _registered_origins(app.name) == []

    _listeners(monkeypatch, ("127.0.0.1", 8000))
    assert runtime_tools.register_runtime_instance(app) is True
    assert _registered_origins(app.name) == ["http://127.0.0.1:8000"]


INTERNAL_ORIGIN = "http://127.0.0.1:46877"
INTERNAL_LISTENER = ("127.0.0.1", 46877)
PUBLIC_LISTENER = ("127.0.0.1", 8765)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """This process runs an installed runtime at ``INTERNAL_ORIGIN``."""

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    installed_runtime.bind_installed_runtime(INTERNAL_ORIGIN)
    yield
    installed_runtime.release_installed_runtime()


def _application(tmp_path, *, runtime_origin: str | None = None) -> Stackemic:
    return Stackemic(
        "installed-runtime-origin",
        stacks=[Item],
        database=testing_database_for([Item]),
        project_root=tmp_path,
        runtime_origin=runtime_origin,
        runtime_tools="dev",
    )


def _registered_origins(app_name: str = "installed-runtime-origin") -> list[str]:
    from stackemic.runtime.codegen.catalog.runtime_registry import iter_runtime_instances

    # Retry threads of applications from earlier tests can still register here.
    return [
        record["origin"] for record in iter_runtime_instances() if record["app_name"] == app_name
    ]


@pytest.mark.parametrize(
    "listeners",
    [(INTERNAL_LISTENER, PUBLIC_LISTENER), (PUBLIC_LISTENER,), ()],
    ids=["internal-and-public", "another-listener-only", "no-visible-listener"],
)
def test_an_installed_runtime_registers_its_internal_address_whatever_listens(
    tmp_path, monkeypatch, installed, listeners
) -> None:
    app = _application(tmp_path)
    _listeners(monkeypatch, *listeners)

    assert runtime_tools.register_runtime_instance(app) is True

    assert _registered_origins() == [INTERNAL_ORIGIN]


def test_the_internal_address_wins_over_every_override(tmp_path, monkeypatch, installed) -> None:
    app = _application(tmp_path, runtime_origin="http://127.0.0.1:8765")
    monkeypatch.setenv("STACKEMIC_DEVTOOLS_ORIGIN", "http://127.0.0.1:9000")
    _listeners(monkeypatch, INTERNAL_LISTENER, PUBLIC_LISTENER, ("127.0.0.1", 9000))

    assert runtime_tools.register_runtime_instance(app) is True

    assert _registered_origins() == [INTERNAL_ORIGIN]
    # Adapter documents and the startup report publish this attribute.
    assert app.runtime_origin == "http://127.0.0.1:8765"


def test_overrides_keep_their_order_outside_an_installed_runtime(monkeypatch) -> None:
    resolve = runtime_identity_module.resolve_runtime_origin
    env = {"STACKEMIC_DEVTOOLS_ORIGIN": "http://127.0.0.1:9000"}
    _listeners(monkeypatch, INTERNAL_LISTENER)

    assert resolve("http://127.0.0.1:8765", env=env) == "http://127.0.0.1:8765"
    assert resolve(None, env=env) == "http://127.0.0.1:9000"
    assert resolve(None, env={}) == INTERNAL_ORIGIN


async def test_an_installed_runtime_registers_when_its_server_listens(
    tmp_path, monkeypatch, installed
) -> None:
    app = _application(tmp_path)
    # The application opened its own port during startup: it is not the runtime address.
    _listeners(monkeypatch, ("127.0.0.1", 5555))
    monkeypatch.setattr(
        runtime_tools,
        "isolated_thread",
        lambda *_args, **_kwargs: pytest.fail("an installed runtime needs no retry"),
    )

    async with app.app.router.lifespan_context(app.app):
        assert _registered_origins() == []
        runtime_tools.register_installed_runtime()
        assert _registered_origins() == [INTERNAL_ORIGIN]


async def test_a_failed_registration_of_an_installed_runtime_logs_one_warning(
    tmp_path, monkeypatch, caplog, installed
) -> None:
    from stackemic.runtime.codegen.catalog import runtime_registry

    def refuse(**_kwargs) -> None:
        raise PermissionError("the cache is read-only")

    app = _application(tmp_path)
    monkeypatch.setattr(runtime_registry, "register_runtime_instance", refuse)

    with caplog.at_level(logging.WARNING, logger="stackemic"):
        async with app.app.router.lifespan_context(app.app):
            runtime_tools.register_installed_runtime()

    warnings = [r for r in caplog.records if "registration failed" in r.getMessage()]
    assert len(warnings) == 1
    assert "PermissionError: the cache is read-only" in warnings[0].getMessage()
    assert INTERNAL_ORIGIN in warnings[0].getMessage()


def test_a_registration_removes_the_records_of_dead_processes(
    tmp_path, monkeypatch, installed
) -> None:
    import psutil
    from stackemic.runtime.codegen.catalog import runtime_registry

    app = _application(tmp_path)
    assert app.runtime_project_ref is not None
    for pid in (1111, 2222):
        runtime_registry.register_runtime_instance(
            project_key=app.runtime_project_ref.key,
            app_name=app.name,
            project_root=str(tmp_path),
            origin="http://127.0.0.1:8001",
            pid=pid,
        )
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid != 1111)

    assert runtime_tools.register_runtime_instance(app) is True

    pids = {
        record["pid"]
        for record in runtime_registry.iter_runtime_instances()
        if record["app_name"] == app.name
    }
    assert pids == {2222, os.getpid()}


async def test_an_installed_runtime_removes_its_record_when_it_stops(tmp_path, installed) -> None:
    app = _application(tmp_path)
    async with app.app.router.lifespan_context(app.app):
        runtime_tools.register_installed_runtime()
        assert _registered_origins() == [INTERNAL_ORIGIN]

    runtime_tools.unregister_installed_runtime()

    assert _registered_origins() == []
