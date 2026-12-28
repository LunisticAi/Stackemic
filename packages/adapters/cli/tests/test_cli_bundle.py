from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from stackemic.adapters.cli.runtime.bundle import CliBundle


def test_cli_bundle_direct_construction_initializes_default_inventory() -> None:
    bundle = CliBundle(app_name="owner", typer_app_name="console", typer_app=object())

    assert bundle.application_mappings == {"console": ()}
    assert bundle.application_native_commands == {"console": ()}
    assert bundle.is_read_only(["--help"]) is False
    assert bundle.command_category(["--help"]) == "cli"
    # ``main`` reports an unknown name together with the names that exist.
    assert bundle.is_read_only(["--help"], application="other") is False
    assert bundle.command_category(["--help"], application="other") == "cli"


def test_cli_bundle_defaults() -> None:
    bundle = CliBundle(app_name="myapp", typer_app_name="myapp")
    assert bundle.app_name == "myapp"
    assert bundle.typer_app_name == "myapp"
    assert bundle.routes == ()
    assert bundle.typer_app is None
    assert bundle.executor is None
    assert bundle.metadata == {}


def test_cli_bundle_with_routes() -> None:
    route = SimpleNamespace(id="test:GET:/test")
    bundle = CliBundle(
        app_name="test",
        typer_app_name="test",
        routes=(route,),
    )
    assert len(bundle.routes) == 1
    assert bundle.routes[0].id == "test:GET:/test"


def test_cli_bundle_with_typer_app() -> None:
    bundle = CliBundle(
        app_name="test",
        typer_app_name="test",
        typer_app="mock-app",
    )
    assert bundle.typer_app == "mock-app"


def test_cli_bundle_help_uses_configured_name_when_runtime_argv_is_python_c(
    capsys: pytest.CaptureFixture[str],
) -> None:
    typer = pytest.importorskip("typer")
    typer_app = typer.Typer()

    @typer_app.callback()
    def root() -> None:
        pass

    @typer_app.command()
    def status() -> None:
        pass

    bundle = CliBundle(
        app_name="inventory-server",
        typer_app_name="inventory-client",
        typer_app=typer_app,
    )

    with patch.object(sys, "argv", ["-c"]):
        assert bundle.main(["--help"]) == 0

    output = capsys.readouterr().out
    assert "Usage: inventory-client [OPTIONS] COMMAND [ARGS]..." in output
    assert "Usage: -c" not in output


def test_cli_bundle_main_selects_named_application(
    capsys: pytest.CaptureFixture[str],
) -> None:
    typer = pytest.importorskip("typer")
    default_app = typer.Typer()
    named_app = typer.Typer(name="support")

    @named_app.command()
    def status() -> None:
        pass

    @named_app.command()
    def health() -> None:
        pass

    bundle = CliBundle(
        app_name="demo",
        typer_app_name="app",
        typer_app=default_app,
        applications={"app": default_app, "support": named_app},
    )

    assert bundle.main(["--help"], application="support") == 0

    output = capsys.readouterr().out
    assert "Usage: support" in output
    assert "status" in output
    assert "Usage: app" not in output


def test_cli_bundle_requires_selection_when_multiple_applications_exist() -> None:
    typer = pytest.importorskip("typer")
    first = typer.Typer(name="first")
    second = typer.Typer(name="second")
    bundle = CliBundle(
        app_name="demo",
        typer_app_name="first",
        typer_app=first,
        applications={"first": first, "second": second},
    )

    with pytest.raises(ValueError, match=r"name is required.*first, second"):
        bundle.main(["--help"])


def test_cli_bundle_with_executor() -> None:
    bundle = CliBundle(
        app_name="test",
        typer_app_name="test",
        executor="mock-executor",
    )
    assert bundle.executor == "mock-executor"


def test_cli_bundle_metadata() -> None:
    bundle = CliBundle(
        app_name="test",
        typer_app_name="test",
        metadata={"version": "1.0.0"},
    )
    assert bundle.metadata == {"version": "1.0.0"}


def test_cli_bundle_declares_only_explicit_read_operations_coalescible() -> None:
    bundle = CliBundle(
        app_name="test",
        typer_app_name="test",
        application_mappings={
            "test": (
                SimpleNamespace(
                    command=("records", "list"), route_spec=SimpleNamespace(http_method="GET")
                ),
                SimpleNamespace(
                    command=("records", "create"), route_spec=SimpleNamespace(http_method="POST")
                ),
            )
        },
        application_native_commands={
            "test": (
                SimpleNamespace(path=("cache", "inspect"), read_only=True),
                SimpleNamespace(path=("cache", "clear"), read_only=False),
            )
        },
    )

    assert bundle.is_read_only(["records", "list", "--limit", "10"])
    assert bundle.is_read_only(["cache", "inspect"])
    assert not bundle.is_read_only(["records", "create", "--name", "one"])
    assert not bundle.is_read_only(["cache", "clear"])
    assert not bundle.is_read_only(["unknown"])


def test_cli_bundle_exposes_bounded_scheduler_categories() -> None:
    bundle = CliBundle(
        app_name="test",
        typer_app_name="test",
        application_mappings={
            "test": (SimpleNamespace(command=("records", "list"), group="records"),)
        },
        application_native_commands={"test": (SimpleNamespace(path=("cache", "inspect")),)},
    )

    assert bundle.command_category(["records", "list", "--limit", "10"]) == "records"
    assert bundle.command_category(["cache", "inspect"]) == "native"
    assert bundle.command_category(["unknown"]) == "cli"


def _two_applications(*, declared: bool) -> tuple[CliBundle, list[str]]:
    called: list[str] = []

    def application(name: str):
        def run(*, args, prog_name, standalone_mode, obj):
            called.append(name)

        return run

    bundle = CliBundle(app_name="tracker", typer_app_name="tracker")
    bundle.typer_app = application("tracker")
    bundle.applications = {"tracker": bundle.typer_app, "audit": application("audit")}
    bundle.default_declared = declared
    return bundle, called


def test_the_unnamed_application_is_the_default_of_several(tmp_path) -> None:
    bundle, called = _two_applications(declared=True)

    assert bundle.main([], workspace=tmp_path) == 0
    assert bundle.main([], workspace=tmp_path, application="audit") == 0
    assert called == ["tracker", "audit"]


def test_named_applications_alone_have_no_default(tmp_path) -> None:
    """The project never published the unnamed application, so nothing may start it by accident."""
    bundle, called = _two_applications(declared=False)

    with pytest.raises(ValueError, match=r"name is required.*audit"):
        bundle.main([], workspace=tmp_path)
    assert called == []
