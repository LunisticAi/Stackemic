# ruff: noqa: F821

from types import SimpleNamespace

import pytest
from stackemic import GET, Artefact, BaseModel, Factory, Orbit, Stack, job, network, watch
from stackemic.core.factories import FactoryExpansionError, expand_factory
from stackemic.plugins.sdk import PluginContribution
from stackemic.runtime.boot.app.composition_resolution import resolve_factory_composition
from stackemic.runtime.boot.app.factory_resolution import expand_factories
from stackemic.vectors import Key, Vector, VectorModel


class _Surface(Stack(BaseModel)):
    __tablename__ = "refresh_declaration_surfaces"

    @GET("context")
    def context(self) -> str:
        return "context"


class _Document(VectorModel):
    __tablename__ = "refresh_declaration_document_template"

    vector_id: Key[str]
    vector: Vector[4]


class _JobBase(Stack(BaseModel)):
    @job
    async def sync(self) -> None:
        return None


class _NetworkBase(Stack(BaseModel)):
    @network(name="refresh.declaration.sync", scope="network")
    async def sync(self) -> None:
        return None


class _WatchBase(Stack(BaseModel)):
    @watch("config/feed.json")
    def reload(self) -> None:
        return None


class _PassivePlugin:
    name = "refresh-declaration-plugin"

    def build(self, _ctx):
        return PluginContribution(provided_capabilities=("refresh-declaration",))


def _catalog() -> SimpleNamespace:
    return SimpleNamespace(entries=[SimpleNamespace(name="Alpha", slug="alpha")])


def test_refreshable_keyword_is_stored_on_the_factory() -> None:
    class RefreshableCatalog(Factory, refreshable=True):
        pass

    class PlainCatalog(Factory):
        pass

    assert Factory.refreshable is False
    assert RefreshableCatalog.refreshable is True
    assert PlainCatalog.refreshable is False


def test_endpoint_only_template_expands_without_error() -> None:
    class EndpointCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class EndpointOnly(Stack(BaseModel)):
                __name__ = f"{entry.name}Endpoint"

                @GET(f"items/{entry.slug}")
                def read(self) -> str:
                    return entry.slug

    expansion = expand_factory(EndpointCatalog)

    assert [stack.__name__ for stack in expansion.stacks] == ["AlphaEndpoint"]


def test_refreshable_hotswap_factory_is_rejected() -> None:
    class HotswapCatalog(Factory, refreshable=True, hotswap=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class EndpointOnly(Stack(BaseModel)):
                __name__ = f"{entry.name}Endpoint"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(HotswapCatalog)

    assert str(excinfo.value) == (
        "Factory 'HotswapCatalog' uses refreshable=True and hotswap=True; "
        "a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_orbits_is_rejected() -> None:
    class OrbitCatalog(Factory, refreshable=True):
        def load(self):
            return SimpleNamespace(plugins=[SimpleNamespace(slug="plan", stacks=(_Surface,))])

        for plugin in data.plugins:

            class PluginOrbit(Orbit):
                slug = plugin.slug
                stacks = plugin.stacks

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(OrbitCatalog)

    assert str(excinfo.value) == (
        "Factory 'OrbitCatalog' uses refreshable=True and generates Orbits; "
        "a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_a_table_is_rejected() -> None:
    class TableCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class TableBacked(Stack(BaseModel)):
                __name__ = f"{entry.name}Table"
                __tablename__ = f"refresh_declaration_{entry.slug}"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(TableCatalog)

    assert str(excinfo.value) == (
        "Factory 'TableCatalog' uses refreshable=True and generates 'AlphaTable', "
        "which declares the table 'refresh_declaration_alpha'; "
        "a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_a_vector_table_is_rejected() -> None:
    class VectorCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class Documents(Artefact(_Document)):
                __name__ = f"{entry.name}Documents"
                __tablename__ = f"refresh_declaration_vectors_{entry.slug}"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(VectorCatalog)

    assert str(excinfo.value) == (
        "Factory 'VectorCatalog' uses refreshable=True and generates 'AlphaDocuments', "
        "which declares the vector table 'refresh_declaration_vectors_alpha'; "
        "a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_a_job_is_rejected() -> None:
    class JobCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class JobBacked(_JobBase):
                __name__ = f"{entry.name}Job"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(JobCatalog)

    assert str(excinfo.value) == (
        "Factory 'JobCatalog' uses refreshable=True and generates 'AlphaJob', "
        "which declares the job 'sync'; a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_a_network_task_is_rejected() -> None:
    class NetworkCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class NetworkBacked(_NetworkBase):
                __name__ = f"{entry.name}Network"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(NetworkCatalog)

    assert str(excinfo.value) == (
        "Factory 'NetworkCatalog' uses refreshable=True and generates 'AlphaNetwork', "
        "which declares the network task 'sync'; a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_a_watched_method_is_rejected() -> None:
    class WatchCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class WatchBacked(_WatchBase):
                __name__ = f"{entry.name}Watch"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(WatchCatalog)

    assert str(excinfo.value) == (
        "Factory 'WatchCatalog' uses refreshable=True and generates 'AlphaWatch', "
        "which declares the watched method 'reload'; a refreshable Factory serves endpoints only."
    )


def test_refreshable_factory_generating_stack_plugins_is_rejected() -> None:
    class PluginCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class PluginBacked(Stack(BaseModel, plugins=[_PassivePlugin()])):
                __name__ = f"{entry.name}Plugin"

    with pytest.raises(FactoryExpansionError) as excinfo:
        expand_factory(PluginCatalog)

    assert str(excinfo.value) == (
        "Factory 'PluginCatalog' uses refreshable=True and generates 'AlphaPlugin', "
        "which declares stack plugins; a refreshable Factory inherits the application's plugins."
    )


def test_manifest_entry_records_refreshable() -> None:
    class ManifestCatalog(Factory, refreshable=True):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class EndpointOnly(Stack(BaseModel)):
                __name__ = f"{entry.name}Manifest"

    class PlainManifestCatalog(Factory):
        def load(self):
            return _catalog()

        for entry in data.entries:

            class EndpointOnly(Stack(BaseModel)):
                __name__ = f"{entry.name}PlainManifest"

    expanded = expand_factories([ManifestCatalog, PlainManifestCatalog])

    assert [entry["refreshable"] for entry in expanded.manifest] == [True, False]


class _RefreshableEndpoints(Factory, refreshable=True):
    def load(self):
        return _catalog()

    for entry in data.entries:

        class EndpointOnly(Stack(BaseModel)):
            __name__ = f"{entry.name}CompositionEndpoint"


def test_composition_records_root_refreshable_factory() -> None:
    composition = resolve_factory_composition(
        stacks=(), factories=(_RefreshableEndpoints,), orbits=(), plugins=(), ctx=None
    )

    assert len(composition.refreshable) == 1
    record = composition.refreshable[0]
    assert record.factory is _RefreshableEndpoints
    assert record.stacks == composition.stacks
    assert [stack.__name__ for stack in record.stacks] == ["AlphaCompositionEndpoint"]
    assert record.expansion_ctx == {"orbits": {}}


def test_refreshable_factory_generated_by_an_orbit_is_rejected() -> None:
    class OrbitParent(Factory):
        def load(self):
            return SimpleNamespace(plugins=[SimpleNamespace(slug="plan")])

        for plugin in data.plugins:

            class PluginOrbit(Orbit):
                slug = plugin.slug
                factories = (_RefreshableEndpoints,)

    with pytest.raises(FactoryExpansionError) as excinfo:
        resolve_factory_composition(
            stacks=(), factories=(OrbitParent,), orbits=(), plugins=(), ctx=None
        )

    assert str(excinfo.value) == (
        "Factory '_RefreshableEndpoints' uses refreshable=True and is generated by "
        "'OrbitParent'; declare refreshable Factories directly in Stackemic(factories=[...])."
    )


def test_refreshable_factory_listed_by_a_declared_orbit_is_rejected() -> None:
    with pytest.raises(FactoryExpansionError) as excinfo:
        resolve_factory_composition(
            stacks=(),
            factories=(),
            orbits=(Orbit("plan", factories=(_RefreshableEndpoints,)),),
            plugins=(),
            ctx=None,
        )

    assert str(excinfo.value) == (
        "Factory '_RefreshableEndpoints' uses refreshable=True and is generated by "
        "'Orbit plan'; declare refreshable Factories directly in Stackemic(factories=[...])."
    )
