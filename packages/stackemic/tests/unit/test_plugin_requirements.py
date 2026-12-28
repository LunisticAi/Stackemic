from __future__ import annotations

import pytest
from stackemic import Orbit, Requirement
from stackemic.plugins import PluginManager
from stackemic.plugins.sdk import PluginContext, PluginContribution


class _App:
    def __init__(self, *, adapters=("starlette",), auth=False):
        self.adapters = {name: object() for name in adapters}
        self._auth_runtime = object() if auth else None
        self._auth_runtimes = {"app": object()} if auth else {}
        self._auth_policies = {"app": object()} if auth else {}
        self.auth_policy = (lambda *_: None) if auth else None
        self.provided_runtime_capabilities: set[str] = set()

    def has_runtime_capability(self, name: str) -> bool:
        normalized = str(name or "").strip().lower()
        if normalized == "auth":
            return bool(
                self._auth_runtime or self._auth_runtimes or self._auth_policies or self.auth_policy
            )
        return normalized in {
            str(value).strip().lower() for value in self.provided_runtime_capabilities
        }


class _ReqPlugin:
    name = "req"

    def __init__(self, reqs):
        self._reqs = reqs

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(requirements=tuple(self._reqs))


class _NamedPlugin:
    name = "present"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


class _TelemetryPlugin:
    name = "telemetry"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(provided_capabilities=("telemetry",))


def _build(app: _App, *plugins) -> PluginManager:
    manager = PluginManager(list(plugins))
    manager.build(
        app,
        database_backend="sqlite",
        base_model=object,
        project_key=None,
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    return manager


def test_adapter_requirement_satisfied() -> None:
    req = Requirement(kind="adapter", name="starlette", reason="needs starlette")
    _build(_App(adapters=("starlette",)), _ReqPlugin([req]))


def test_adapter_requirement_missing() -> None:
    req = Requirement(kind="adapter", name="fastmcp", reason="needs fastmcp")
    with pytest.raises(RuntimeError, match="adapter='fastmcp'"):
        _build(_App(adapters=("starlette",)), _ReqPlugin([req]))


def test_plugin_requirement_satisfied() -> None:
    req = Requirement(kind="plugin", name="present", reason="depends on plugin")
    _build(_App(), _NamedPlugin(), _ReqPlugin([req]))


def test_plugin_requirement_missing() -> None:
    req = Requirement(kind="plugin", name="missing", reason="depends on plugin")
    with pytest.raises(RuntimeError, match="plugin='missing'"):
        _build(_App(), _ReqPlugin([req]))


def test_runtime_capability_requirement_satisfied_from_plugin_contributions() -> None:
    req = Requirement(kind="runtime_capability", name="telemetry", reason="requires telemetry")
    app = _App()
    manager = _build(app, _ReqPlugin([req]), _TelemetryPlugin())
    manager.configure(app)
    app.provided_runtime_capabilities = set(manager.provided_capabilities())

    assert app.has_runtime_capability("telemetry")


def test_runtime_capability_requirement_missing() -> None:
    req = Requirement(kind="runtime_capability", name="telemetry", reason="requires telemetry")
    app = _App()
    manager = _build(app, _ReqPlugin([req]))
    with pytest.raises(RuntimeError, match="runtime_capability='telemetry'"):
        manager.configure(app)


def test_auth_runtime_capability_requirement() -> None:
    req = Requirement(kind="runtime_capability", name="auth", reason="requires auth")
    app_with_auth = _App(auth=True)
    manager = _build(app_with_auth, _ReqPlugin([req]))
    manager.configure(app_with_auth)
    app_without_auth = _App(auth=False)
    manager = _build(app_without_auth, _ReqPlugin([req]))
    with pytest.raises(RuntimeError, match="runtime_capability='auth'"):
        manager.configure(app_without_auth)


class _OrbitApp(_App):
    def __init__(self, *orbits, **kwargs):
        super().__init__(**kwargs)
        self.orbits = {orbit.slug: orbit for orbit in orbits}


def test_plugin_that_requires_an_orbit_is_satisfied_by_its_slug() -> None:
    req = Requirement(kind="orbit", name="commands", reason="runs commands")

    _build(_OrbitApp(Orbit("commands")), _ReqPlugin([req]))


def test_plugin_that_requires_a_missing_orbit_is_refused() -> None:
    req = Requirement(kind="orbit", name="commands", reason="runs commands")

    with pytest.raises(RuntimeError, match="plugin 'req'.*orbit='commands'. runs commands"):
        _build(_OrbitApp(), _ReqPlugin([req]))


@pytest.mark.parametrize("kind", ["adapter", "plugin", "orbit"])
def test_orbit_with_a_missing_requirement_is_refused_when_plugins_are_built(kind: str) -> None:
    orbit = Orbit(
        "reports", requirements=(Requirement(kind=kind, name="missing", reason="reads data"),)
    )

    with pytest.raises(RuntimeError, match=f"Orbit 'reports': {kind}='missing'. reads data"):
        _build(_OrbitApp(orbit))


def test_orbit_requirements_accept_a_present_adapter_plugin_and_orbit() -> None:
    orbit = Orbit(
        "reports",
        requirements=(
            Requirement(kind="adapter", name="starlette", reason="serves reports"),
            Requirement(kind="plugin", name="present", reason="reads data"),
            Requirement(kind="orbit", name="git", reason="reads commits"),
        ),
    )

    _build(_OrbitApp(orbit, Orbit("git")), _NamedPlugin())


def test_orbit_runtime_capability_is_checked_after_configuration() -> None:
    orbit = Orbit(
        "reports",
        requirements=(
            Requirement(kind="runtime_capability", name="telemetry", reason="records traces"),
        ),
    )
    app = _OrbitApp(orbit)
    _build(app, _TelemetryPlugin()).configure(app)

    manager = _build(app)
    with pytest.raises(RuntimeError, match="Orbit 'reports': runtime_capability='telemetry'"):
        manager.configure(app)


def test_an_optional_orbit_requirement_does_not_stop_the_application() -> None:
    orbit = Orbit(
        "reports",
        requirements=(
            Requirement(kind="orbit", name="git", required=False, reason="reads commits"),
        ),
    )

    _build(_OrbitApp(orbit))


def test_requirement_refuses_an_unknown_kind_and_an_empty_name() -> None:
    with pytest.raises(ValueError, match="Requirement kind"):
        Requirement(kind="service", name="git", reason="reads commits")
    with pytest.raises(ValueError, match="Requirement name"):
        Requirement(kind="orbit", name=" ", reason="reads commits")
    with pytest.raises(TypeError, match="requirements must contain Requirement values"):
        Orbit("reports", requirements=("git",))
