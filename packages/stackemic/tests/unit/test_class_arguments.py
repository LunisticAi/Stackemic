"""An option that takes an object also takes its class."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, Orbit, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.orbits.git import Git
from stackemic.plugins.sdk import PluginContext, PluginContribution
from stackemic.plugins.timestamps import Timestamps
from stackemic.tooling.testing.helpers import LifespanTestClient


class Notes(Stack(BaseModel)):
    __route__ = "notes"

    @GET("ping", auth=False)
    async def ping(self) -> str:
        return "pong"


class Region:
    """A plugin that cannot be made without its options."""

    name = "region"

    def __init__(self, code: str, *, zone: str, label: str = "") -> None:
        self.code, self.zone, self.label = code, zone, label

    def build(self, ctx: PluginContext) -> PluginContribution:
        del ctx
        return PluginContribution()


def _app(**options: Any) -> Stackemic:
    return Stackemic("notes", **{"stacks": [Notes], "database": SQLite(), **options})


def _plugin_names(app: Stackemic) -> list[str]:
    return [plugin.name for plugin in app.declared_plugins]


def test_the_application_takes_the_classes_of_its_parts() -> None:
    app = _app(orbits=[Git], plugins=[Timestamps], adapters=[StarletteAdapter], database=SQLite)

    assert type(app.orbits["git"]) is Git
    assert "timestamps" in _plugin_names(app)
    assert type(app.adapters["starlette"]) is StarletteAdapter
    assert str(app.database_url) == str(_app().database_url)


def test_an_application_made_from_classes_serves_and_stops() -> None:
    app = _app(orbits=[Git], plugins=[Timestamps], adapters=[StarletteAdapter], database=SQLite)

    with LifespanTestClient(app.app) as client:
        assert client.get("/notes/ping").json() == "pong"


def test_classes_and_objects_can_be_mixed(tmp_path: Path) -> None:
    class Second(Orbit):
        def __init__(self) -> None:
            super().__init__("second")

    app = _app(orbits=[Git(tmp_path), Second], plugins=[Timestamps(), Region("eu", zone="a")])

    assert list(app.orbits) == ["git", "second"]
    assert _plugin_names(app)[:2] == ["timestamps", "region"]


def test_each_application_gets_its_own_object() -> None:
    first, second = _app(plugins=[Timestamps]), _app(plugins=[Timestamps])

    assert first.declared_plugins[0] is not second.declared_plugins[0]


def test_a_class_disables_a_default_plugin() -> None:
    by_class = _app(disabled_plugins=[Timestamps])
    by_object = _app(disabled_plugins=[Timestamps()])

    assert [type(plugin) for plugin in by_class.disabled_plugins] == [
        type(plugin) for plugin in by_object.disabled_plugins
    ]


def test_a_plugin_that_needs_configuration_can_be_disabled_by_its_class() -> None:
    from stackemic.plugins.auth import Auth

    assert type(_app(disabled_plugins=[Auth]).disabled_plugins[0]) is Auth


def test_a_stack_takes_plugin_classes() -> None:
    class Item(BaseModel):
        __tablename__ = "class_arguments_item"

    for stack in (Stack(Item, Timestamps), Stack(Item, plugins=[Timestamps])):
        assert [type(plugin) for plugin in stack.get_plugins()] == [Timestamps]
    disabled = Stack(Item, disabled_plugins=[Timestamps]).get_disabled_plugins()
    assert [type(plugin) for plugin in disabled] == [Timestamps]


def test_an_orbit_takes_plugin_classes() -> None:
    orbit = Orbit("reports", plugins=[Timestamps], disabled_plugins=[Timestamps])

    assert type(orbit.plugins[0]) is Timestamps
    assert type(orbit.disabled_plugins[0]) is Timestamps


@pytest.mark.parametrize("place", ["app", "stack", "orbit"])
def test_the_error_names_the_options_that_a_class_needs(place: str) -> None:
    class Item(BaseModel):
        __tablename__ = f"class_arguments_required_{place}"

    make = {
        "app": lambda: _app(plugins=[Region]),
        "stack": lambda: Stack(Item, plugins=[Region]),
        "orbit": lambda: Orbit("reports", plugins=[Region]),
    }[place]

    with pytest.raises(
        TypeError, match=r"plugins=: Region needs code, zone\. Write Region\(code=\.\.\., zone="
    ):
        make()


def test_the_error_names_the_options_of_an_orbit_and_a_database() -> None:
    class Remote(SQLite):
        def __init__(self, url: str) -> None:
            super().__init__(url)

    with pytest.raises(TypeError, match=r"orbits=: Orbit needs slug\. Write Orbit\(slug=\.\.\.\)"):
        _app(orbits=[Orbit])
    with pytest.raises(TypeError, match=r"database=: Remote needs url\. Write Remote\(url="):
        _app(database=Remote)


def test_an_error_of_the_constructor_is_not_hidden() -> None:
    class Broken(Region):
        def __init__(self) -> None:
            raise RuntimeError("no licence")

    with pytest.raises(RuntimeError, match="no licence"):
        _app(plugins=[Broken])


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"plugins": [dict]}, r"plugins\[0\] must be"),
        ({"orbits": [dict]}, "orbits= expects Orbit"),
        ({"adapters": [dict]}, "Adapter"),
        ({"database": dict}, "database must implement"),
    ],
)
def test_a_class_of_another_kind_is_refused(options: dict[str, Any], message: str) -> None:
    with pytest.raises((TypeError, ValueError), match=message):
        _app(**options)
