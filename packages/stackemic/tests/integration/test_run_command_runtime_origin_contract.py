from __future__ import annotations

from types import SimpleNamespace

from stackemic.tooling.commands import run as run_command


class _FakeUvicorn:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run(self, app, **kwargs):
        self.calls.append({"app": app, **kwargs})


def _args(host: str) -> SimpleNamespace:
    return SimpleNamespace(
        app=f"{__name__}:app",
        host=host,
        port=8000,
        reload=False,
        processes=1,
        log_level="info",
    )


class _State:
    def __init__(self, instance):
        self.stackemic_instance = instance


class _App:
    def __init__(self, instance):
        self.state = _State(instance)


instance = SimpleNamespace(runtime_origin=None)
app = _App(instance)


def test_run_command_injects_explicit_runtime_origin_for_loopback_host(monkeypatch) -> None:
    fake = _FakeUvicorn()
    monkeypatch.setitem(__import__("sys").modules, "uvicorn", fake)
    result = run_command._run_server(_args("127.0.0.1"))
    assert result == 0
    assert instance.runtime_origin == "http://127.0.0.1:8000"


def test_run_command_disables_live_discovery_for_non_loopback_host(monkeypatch) -> None:
    fake = _FakeUvicorn()
    monkeypatch.setitem(__import__("sys").modules, "uvicorn", fake)
    result = run_command._run_server(_args("0.0.0.0"))
    assert result == 0
    assert instance.runtime_origin is None
