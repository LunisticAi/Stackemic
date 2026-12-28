# Factory source bindings such as data and entry are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.runtime import FactoryRefreshFailed
from typer.testing import CliRunner

CATALOG: list[str] = ["alpha"]


class Catalog(Factory, refreshable=True):
    def load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name=name.capitalize(), slug=name) for name in CATALOG]
        )

    for entry in data.entries:

        class Item(Stack(BaseModel)):
            __name__ = f"{entry.name}Item"

            @GET(f"items/{entry.slug}", auth=False)
            def read(self) -> dict:
                return {"item": entry.slug}


@pytest.fixture(autouse=True)
def _reset_catalog():
    CATALOG[:] = ["alpha"]
    yield
    CATALOG[:] = ["alpha"]


def _app(**options):
    app = Stackemic(
        "cli-refresh",
        factories=[Catalog],
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    return app, app.typer.application("ops", endpoints="*", **options)


def _refresh(app):
    return asyncio.run(app.factories.refresh(Catalog))


def test_refresh_rebuilds_commands_in_the_same_typer_object() -> None:
    app, cli_app = _app()
    runner = CliRunner()
    assert runner.invoke(cli_app, ["betaitem", "read"]).exit_code != 0

    CATALOG.append("beta")
    _refresh(app)

    assert app.typer._applications["ops"] is cli_app
    result = runner.invoke(cli_app, ["betaitem", "read"])
    assert result.exit_code == 0
    assert '"item": "beta"' in result.output
    assert runner.invoke(cli_app, ["alphaitem", "read"]).exit_code == 0

    CATALOG.remove("alpha")
    _refresh(app)
    assert app.typer._applications["ops"] is cli_app
    assert runner.invoke(cli_app, ["alphaitem", "read"]).exit_code != 0


def test_catalog_and_policies_follow_the_refresh() -> None:
    app, _cli_app = _app()
    assert app.cli.to_dict()["application_commands"]["ops"] == ["alphaitem read"]
    assert app.cli.is_read_only(["betaitem", "read"], "ops") is False

    CATALOG.append("beta")
    _refresh(app)

    assert sorted(app.cli.to_dict()["application_commands"]["ops"]) == [
        "alphaitem read",
        "betaitem read",
    ]
    assert app.cli.is_read_only(["betaitem", "read"], "ops") is True
    assert app.cli.command_category(["betaitem", "read"], "ops") == app.cli.command_category(
        ["alphaitem", "read"], "ops"
    )
    assert app.cli.command_category(["betaitem", "read"], "ops") != "cli"
    projected = {
        row.route_id
        for row in app.outputs["cli"].projection.routes
        if row.metadata.get("application") == "ops"
    }
    assert projected == {route.id for route in app.config.routes}


def test_failed_refresh_keeps_the_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    app, cli_app = _app()

    def broken_load(self):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(Catalog, "load", broken_load)

    with pytest.raises(FactoryRefreshFailed):
        _refresh(app)

    assert app.cli.to_dict()["application_commands"]["ops"] == ["alphaitem read"]
    assert CliRunner().invoke(cli_app, ["alphaitem", "read"]).exit_code == 0


def test_registry_refuses_definitions_after_serving_starts() -> None:
    app, _cli_app = _app()
    app.runtime_state.lifespan_active = True

    with pytest.raises(
        RuntimeError,
        match="Typer application definitions must be completed before serving starts.",
    ):
        app.typer.application("late", endpoints="*")


class Base(Stack(BaseModel)):
    @GET("base", auth=False)
    def read(self) -> dict:
        return {"base": "read"}


def test_factory_selector_follows_the_refresh_next_to_authored_commands() -> None:
    CATALOG.clear()
    app = Stackemic(
        "cli-factory-selector",
        stacks=[Base],
        factories=[Catalog],
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    cli_app = app.typer.application("ops", endpoints=["Base.read", "Catalog.*"])
    runner = CliRunner()
    assert runner.invoke(cli_app, ["base", "read"]).exit_code == 0
    assert runner.invoke(cli_app, ["alphaitem", "read"]).exit_code != 0

    CATALOG.extend(["alpha", "beta"])
    _refresh(app)
    assert runner.invoke(cli_app, ["alphaitem", "read"]).exit_code == 0
    assert runner.invoke(cli_app, ["betaitem", "read"]).exit_code == 0

    CATALOG.remove("alpha")
    _refresh(app)
    assert runner.invoke(cli_app, ["alphaitem", "read"]).exit_code != 0
    assert runner.invoke(cli_app, ["betaitem", "read"]).exit_code == 0
    assert runner.invoke(cli_app, ["base", "read"]).exit_code == 0


def test_service_commands_run_on_the_refreshed_graph() -> None:
    app, _cli_app = _app(run_in="service")
    CATALOG.append("beta")
    _refresh(app)
    (mapping,) = [
        mapping
        for mapping in app.cli.application_mappings["ops"]
        if mapping.command == ("betaitem", "read")
    ]

    reply = asyncio.run(
        app.cli.run_service_operation(
            {
                "application": "ops",
                "command": mapping.command,
                "route_id": mapping.route_spec.id,
                "kwargs": {},
                "output": "json",
                "workspace": ".",
                "application_context": {"headers": {}},
            }
        )
    )

    assert '"item": "beta"' in reply["result"]
