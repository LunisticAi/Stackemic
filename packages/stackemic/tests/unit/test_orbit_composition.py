from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from anyio.from_thread import start_blocking_portal
from stackemic import GET, Artefact, BaseModel, Factory, Orbit, Requirement, Stack, Stackemic
from stackemic.core.factories import FactoryExpansionError, expand_factory
from stackemic.databases import SQLite
from stackemic.errors import StackemicError
from stackemic.plugins.sdk import PluginContribution
from stackemic.runtime.boot.app.lifespan import build_lifespan_context


class HostSurface(Stack(BaseModel)):
    __tablename__ = "orbit_host_surfaces"

    @GET("context")
    def context(self) -> dict[str, str]:
        return {
            "host": self.ctx.host,
            "runtime": self.ctx.orbits.planner.runtime,
        }


class OrbitSurface(Stack(BaseModel)):
    __tablename__ = "orbit_surfaces"

    @GET("context")
    def context(self, runtime: str = "planner") -> str:
        return self.ctx.orbits.planner.runtime


class OrbitPlugin:
    name = "orbit-plugin"

    def build(self, _ctx):
        return PluginContribution(provided_capabilities=("orbit-runtime",))


class OrbitArtefactFactory(Factory):
    tag = "orbit-artefacts"

    def load(self, ctx):
        return SimpleNamespace(resources=ctx["orbits"]["planner"]["resources"])

    for resource in data.resources:  # noqa: F821

        class GeneratedSurface(Artefact(BaseModel)):
            __name__ = f"{resource.name}OrbitSurface"  # noqa: F821
            __tablename__ = f"orbit_{resource.slug}"  # noqa: F821


def _plugin_definition(*, ctx=None):
    return SimpleNamespace(
        slug="planner",
        stacks=(OrbitSurface,),
        factories=(OrbitArtefactFactory,),
        plugins=(OrbitPlugin(),),
        ctx=ctx
        or {
            "runtime": "planner",
            "resources": [SimpleNamespace(name="Plan", slug="plans")],
        },
        metadata={"owner": "workbench"},
    )


class WorkbenchPluginFactory(Factory):
    tag = "workbench-plugins"

    def load(self):
        return SimpleNamespace(plugins=[_plugin_definition()])

    for plugin in data.plugins:  # noqa: F821

        class PluginOrbit(Orbit):
            slug = plugin.slug  # noqa: F821
            stacks = plugin.stacks  # noqa: F821
            factories = plugin.factories  # noqa: F821
            plugins = plugin.plugins  # noqa: F821
            ctx = plugin.ctx  # noqa: F821
            metadata = plugin.metadata  # noqa: F821


def _database() -> SQLite:
    return SQLite()


def _stackemic(*args, **kwargs):
    kwargs.setdefault("mode", "dev")
    kwargs.setdefault("schema_management", {"mode": "bootstrap"})
    return Stackemic(*args, **kwargs)


@contextmanager
def _active_lifespan(app):
    lifespan = build_lifespan_context(app)(app.app)
    with start_blocking_portal(backend="asyncio") as portal:
        portal.call(lifespan.__aenter__)
        try:
            yield
        finally:
            portal.call(lifespan.__aexit__, None, None, None)


def test_factory_expansion_returns_rendered_orbits() -> None:
    expansion = expand_factory(WorkbenchPluginFactory)

    assert expansion.stacks == ()
    assert len(expansion.orbits) == 1
    orbit = expansion.orbits[0]
    assert orbit.slug == "planner"
    assert orbit.stacks == (OrbitSurface,)
    assert orbit.factories == (OrbitArtefactFactory,)
    assert len(orbit.plugins) == 1
    assert orbit.ctx["runtime"] == "planner"
    assert orbit.metadata == {"owner": "workbench"}


def test_factory_orbit_composes_stacks_factories_plugins_and_context() -> None:
    app = _stackemic(
        "orbit-test",
        stacks=[HostSurface],
        factories=[WorkbenchPluginFactory],
        database=_database(),
        ctx={"host": "workbench"},
        policy_defaults={"auth": {"enabled": False}},
    )

    assert {stack.__name__ for stack in app._stacks} == {
        "HostSurface",
        "OrbitSurface",
        "PlanOrbitSurface",
    }
    assert app.has_runtime_capability("orbit-runtime") is True
    with _active_lifespan(app):
        assert app.stack(HostSurface).context() == {
            "host": "workbench",
            "runtime": "planner",
        }
    assert tuple(app.orbits) == ("planner",)
    assert app.orbit_manifest[0]["factory"] == "WorkbenchPluginFactory"


def test_factory_orbit_callable_context_is_resolved_per_request() -> None:
    calls = []

    def orbit_ctx(**kwargs):
        calls.append(kwargs)
        return {"runtime": kwargs["payload"].get("runtime", "planner")}

    class ProviderFactory(Factory):
        def load(self):
            return SimpleNamespace(plugins=[_plugin_definition(ctx=orbit_ctx)])

        for plugin in data.plugins:  # noqa: F821

            class PluginOrbit(Orbit):
                slug = plugin.slug  # noqa: F821
                stacks = plugin.stacks  # noqa: F821
                ctx = plugin.ctx  # noqa: F821

    app = _stackemic(
        "orbit-provider-test",
        factories=[ProviderFactory],
        database=_database(),
        policy_defaults={"auth": {"enabled": False}},
    )

    with _active_lifespan(app):
        assert app.stack(OrbitSurface).context(runtime="reviewer") == "reviewer"
    assert len(calls) == 1
    assert calls[0]["app"] is app


def test_root_factory_reads_every_static_orbit() -> None:
    seen = []

    class RootFactory(Factory):
        def load(self, ctx):
            seen.append({slug: dict(values) for slug, values in ctx["orbits"].items()})
            return SimpleNamespace(plugins=[])

        for plugin in data.plugins:  # noqa: F821

            class NoOrbit(Orbit):
                slug = plugin.slug  # noqa: F821

    _stackemic(
        "root-factory-orbits-test",
        stacks=[HostSurface],
        orbits=[Orbit("first", ctx={"runtime": "one"}), Orbit("second", ctx={"runtime": "two"})],
        factories=[RootFactory],
        database=_database(),
    )

    assert seen == [{"first": {"runtime": "one"}, "second": {"runtime": "two"}}]


def test_factory_rejects_duplicate_generated_orbit_slugs() -> None:
    class DuplicateOrbitFactory(Factory):
        def load(self):
            first = _plugin_definition()
            second = _plugin_definition()
            return SimpleNamespace(plugins=[first, second])

        for plugin in data.plugins:  # noqa: F821

            class PluginOrbit(Orbit):
                slug = plugin.slug  # noqa: F821
                stacks = plugin.stacks  # noqa: F821

    with pytest.raises(FactoryExpansionError, match="duplicate Orbit slug 'planner'"):
        _stackemic(
            "duplicate-orbit-test",
            factories=[DuplicateOrbitFactory],
            database=_database(),
        )


def test_factory_orbit_cycle_is_rejected() -> None:
    cycle_source = SimpleNamespace(plugins=[])

    class CycleFactory(Factory):
        def load(self):
            return cycle_source

        for plugin in data.plugins:  # noqa: F821

            class PluginOrbit(Orbit):
                slug = plugin.slug  # noqa: F821
                stacks = plugin.stacks  # noqa: F821
                factories = plugin.factories  # noqa: F821

    cycle_source.plugins = [
        SimpleNamespace(
            slug="cycle",
            stacks=(OrbitSurface,),
            factories=(CycleFactory,),
        )
    ]

    with pytest.raises(FactoryExpansionError, match="Factory cycle detected"):
        _stackemic(
            "orbit-cycle-test",
            factories=[CycleFactory],
            database=_database(),
        )


def test_hotswap_factory_cannot_generate_orbits() -> None:
    class HotOrbitFactory(Factory, hotswap=True):
        def load(self):
            return SimpleNamespace(plugins=[_plugin_definition()])

        for plugin in data.plugins:  # noqa: F821

            class PluginOrbit(Orbit):
                slug = plugin.slug  # noqa: F821
                stacks = plugin.stacks  # noqa: F821

    with pytest.raises(FactoryExpansionError, match="cannot use hotswap=True"):
        _stackemic(
            "hotswap-orbit-test",
            factories=[HotOrbitFactory],
            database=_database(),
        )


def test_factory_orbit_context_provider_must_return_mapping() -> None:
    class InvalidContextFactory(Factory):
        def load(self):
            return SimpleNamespace(plugins=[_plugin_definition(ctx=lambda **_kwargs: "invalid")])

        for plugin in data.plugins:  # noqa: F821

            class PluginOrbit(Orbit):
                slug = plugin.slug  # noqa: F821
                stacks = plugin.stacks  # noqa: F821
                ctx = plugin.ctx  # noqa: F821

    app = _stackemic(
        "invalid-orbit-context-test",
        factories=[InvalidContextFactory],
        database=_database(),
        debug_errors=False,
        policy_defaults={"auth": {"enabled": False}},
    )

    with _active_lifespan(app):
        with pytest.raises(StackemicError, match="Internal server error"):
            app.stack(OrbitSurface).context()


def test_factory_orbits_reserve_host_context_namespace() -> None:
    with pytest.raises(ValueError, match="reserved 'orbits' key"):
        _stackemic(
            "reserved-orbit-context-test",
            factories=[WorkbenchPluginFactory],
            database=_database(),
            ctx={"orbits": {}},
        )


def test_static_orbit_composes_through_the_same_runtime_graph() -> None:
    orbit = Orbit(
        "planner",
        stacks=(OrbitSurface,),
        factories=(OrbitArtefactFactory,),
        plugins=(OrbitPlugin(),),
        ctx={
            "runtime": "planner",
            "resources": [SimpleNamespace(name="Plan", slug="plans")],
        },
        metadata={"owner": "host"},
    )

    app = _stackemic(
        "static-orbit-test",
        stacks=[HostSurface],
        orbits=[orbit],
        database=_database(),
        ctx={"host": "application"},
        policy_defaults={"auth": {"enabled": False}},
    )

    assert {stack.__name__ for stack in app._stacks} == {
        "HostSurface",
        "OrbitSurface",
        "PlanOrbitSurface",
    }
    assert app.has_runtime_capability("orbit-runtime") is True
    with _active_lifespan(app):
        assert app.stack(HostSurface).context() == {
            "host": "application",
            "runtime": "planner",
        }
    assert app.orbits == {"planner": orbit}
    assert app.orbit_manifest[0]["factory"] is None


def test_static_and_factory_generated_orbits_share_one_graph() -> None:
    static_orbit = Orbit("audit", metadata={"source": "host"})

    app = _stackemic(
        "mixed-orbit-test",
        orbits=[static_orbit],
        factories=[WorkbenchPluginFactory],
        database=_database(),
    )

    assert tuple(app.orbits) == ("audit", "planner")
    assert [entry["factory"] for entry in app.orbit_manifest] == [
        None,
        "WorkbenchPluginFactory",
    ]


def test_static_and_generated_orbits_reject_duplicate_slugs() -> None:
    with pytest.raises(FactoryExpansionError, match="duplicate Orbit slug 'planner'"):
        _stackemic(
            "mixed-duplicate-orbit-test",
            orbits=[Orbit("planner")],
            factories=[WorkbenchPluginFactory],
            database=_database(),
        )


def test_static_orbits_reject_non_orbit_entries() -> None:
    with pytest.raises(TypeError, match="orbits= expects Orbit instances"):
        _stackemic(
            "invalid-static-orbit-test",
            orbits=[object()],
            database=_database(),
        )


def test_stackemic_without_factory_orbits_keeps_existing_context_shape() -> None:
    app = _stackemic(
        "no-orbit-test",
        stacks=[HostSurface],
        database=_database(),
        ctx={"host": "workbench"},
    )

    assert app.ctx == {"host": "workbench"}
    assert app.orbits == {}
    assert app.orbit_manifest == ()


def test_application_does_not_start_when_an_orbit_requirement_is_missing() -> None:
    orbit = Orbit(
        "reports",
        requirements=(Requirement(kind="orbit", name="git", reason="reads commits"),),
    )

    with pytest.raises(RuntimeError, match="Orbit 'reports': orbit='git'. reads commits"):
        _stackemic(
            "missing-orbit-test", stacks=[OrbitSurface], orbits=[orbit], database=_database()
        )

    app = _stackemic(
        "present-orbit-test",
        stacks=[OrbitSurface],
        orbits=[orbit, Orbit("git")],
        database=_database(),
    )
    assert app.orbit_manifest[0]["requirements"] == (
        {"kind": "orbit", "name": "git", "reason": "reads commits", "required": True},
    )


def test_a_factory_generated_orbit_keeps_its_requirements() -> None:
    class RequiringFactory(Factory):
        def load(self):
            return SimpleNamespace(plugins=[SimpleNamespace(slug="reports")])

        for plugin in data.plugins:  # noqa: F821

            class PluginOrbit(Orbit):
                slug = plugin.slug  # noqa: F821
                requirements = (Requirement(kind="orbit", name="git", reason="reads commits"),)

    with pytest.raises(RuntimeError, match="Orbit 'reports': orbit='git'"):
        _stackemic(
            "generated-orbit-test",
            stacks=[OrbitSurface],
            factories=[RequiringFactory],
            database=_database(),
        )
