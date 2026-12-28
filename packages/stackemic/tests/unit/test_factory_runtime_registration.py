# Factory source bindings such as data and team are injected by the Factory metaclass.
# ruff: noqa: F821

from types import SimpleNamespace

import pytest
from stackemic import Artefact, BaseModel, Factory, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.runtime.codegen.artifacts.catalog import ArtefactCatalog


class WorkbenchFactory(Factory):
    tag = "workbench"

    def load(self):
        return SimpleNamespace(
            teams=[
                SimpleNamespace(name="Research", slug="factory_research", agents=[]),
                SimpleNamespace(name="Coding", slug="factory_coding", agents=[]),
            ]
        )

    for team in data.teams:

        class TeamRun(Artefact(BaseModel)):
            __name__ = f"{team.name}Run"
            __tablename__ = f"{team.slug}_runs"
            run_id: str
            status: str


class NormalModel(BaseModel):
    __tablename__ = "normal_items"
    id: int
    name: str


def _stackemic(*args, **kwargs):
    kwargs.setdefault("mode", "dev")
    kwargs.setdefault("schema_management", {"mode": "bootstrap"})
    return Stackemic(*args, **kwargs)


def test_factories_argument_expands_products():
    api = _stackemic(
        "test",
        stacks=[Stack(NormalModel)],
        factories=[WorkbenchFactory],
        database=SQLite(),
    )

    stack_names = {stack.__name__ for stack in api._stacks}
    assert {"ResearchRun", "CodingRun"}.issubset(stack_names)
    assert "NormalModel" in {spec.name for spec in api.config.models.values()}
    assert len(api._stacks) == 3


def test_factories_only_no_normal_stacks():
    api = _stackemic(
        "test",
        factories=[WorkbenchFactory],
        database=SQLite(),
    )

    stack_names = {stack.__name__ for stack in api._stacks}
    assert {"ResearchRun", "CodingRun"}.issubset(stack_names)
    assert len(api._stacks) == 2


def test_factory_in_stacks_raises_error():
    with pytest.raises(TypeError, match="Factory"):
        _stackemic(
            "test",
            stacks=[WorkbenchFactory],
            database=SQLite(),
        )


def test_factory_in_stacks_with_normal_stacks_raises_error():
    with pytest.raises(TypeError, match="Factory"):
        _stackemic(
            "test",
            stacks=[Stack(NormalModel), WorkbenchFactory],
            database=SQLite(),
        )


def test_no_factories_still_works():
    api = _stackemic(
        "test",
        stacks=[Stack(NormalModel)],
        database=SQLite(),
    )
    assert len(api._stacks) == 1
    assert api._factory_manifest == []


def test_artefact_catalog_registered():
    api = _stackemic(
        "test",
        stacks=[Stack(NormalModel)],
        factories=[WorkbenchFactory],
        database=SQLite(),
    )
    assert isinstance(api._artefact_catalog, ArtefactCatalog)


def test_factory_manifest_contains_all_fields():
    api = _stackemic(
        "test",
        stacks=[Stack(NormalModel)],
        factories=[WorkbenchFactory],
        database=SQLite(),
    )

    manifest = api._factory_manifest
    assert len(manifest) == 1
    entry = manifest[0]
    assert entry["factory"] == "WorkbenchFactory"
    assert entry["tag"] == "workbench"
    assert "hotswap" in entry
    assert len(entry["artefacts"]) == 2
    for artefact in entry["artefacts"]:
        assert "name" in artefact
        assert "table_name" in artefact
        assert "selectors" in artefact
        assert "fingerprint" in artefact
        assert "source" in artefact
        assert artefact["source"] == {"kind": "template"}


def test_factory_manifest_has_correct_artefact_names():
    api = _stackemic(
        "test",
        factories=[WorkbenchFactory],
        database=SQLite(),
    )

    manifest = api._factory_manifest
    artefact_names = {a["name"] for a in manifest[0]["artefacts"]}
    assert artefact_names == {"ResearchRun", "CodingRun"}
    table_names = {a["table_name"] for a in manifest[0]["artefacts"]}
    assert table_names == {"factory_research_runs", "factory_coding_runs"}


def test_factory_manifest_preserves_hotswap_default():
    api = _stackemic(
        "test",
        factories=[WorkbenchFactory],
        database=SQLite(),
    )

    assert api._factory_manifest[0]["hotswap"] is False


def test_artefact_catalog_maps_templates_to_generated():
    from stackemic.core.factories.base import StackTemplate as StackTemplate

    api = _stackemic(
        "test",
        factories=[WorkbenchFactory],
        database=SQLite(),
    )

    catalog = api._artefact_catalog
    templates = getattr(WorkbenchFactory, "__stackemic_factory_templates__", ())
    for template in templates:
        generated = catalog.resolve(template.cls)
        assert len(generated) >= 1
        for gs in generated:
            assert hasattr(gs, "get_config")
            assert hasattr(gs, "__tablename__")


def test_non_factory_in_factories_raises():
    with pytest.raises(TypeError, match="factories= expects Factory"):
        _stackemic(
            "test",
            stacks=[Stack(NormalModel)],
            factories=[NormalModel],
            database=SQLite(),
        )


def test_factories_argument_does_not_accept_instantiated_objects():
    with pytest.raises(TypeError, match="factories= expects Factory"):
        _stackemic(
            "test",
            stacks=[Stack(NormalModel)],
            factories=["not_a_class"],
            database=SQLite(),
        )


def test_no_factories_and_no_stacks_raises():
    with pytest.raises(ValueError, match="at least one stack"):
        _stackemic(
            "test",
            database=SQLite(),
        )


def test_prepare_stack_does_not_register():
    class PreparedModel(BaseModel):
        __tablename__ = "prepared_items"
        id: int
        name: str

    prepared = Stack(PreparedModel)
    api = _stackemic("test", stacks=[Stack(NormalModel)], database=SQLite())

    result = api._prepare_stack(prepared)

    assert result is prepared
    assert prepared._instance is api
    assert prepared not in api._stacks
