from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import CliCommandResult, TyperAdapter, current_cli_workspace
from stackemic.adapters.cli.command import compile_local_commands
from stackemic.tooling.testing.helpers import testing_database_for
from typer.testing import CliRunner


def _context(*, extensions=()):
    return SimpleNamespace(
        output_name="cli",
        adapter_name="cli",
        routes=(),
        executor=object(),
        adapter_extensions={"cli": extensions},
    )


def _app():
    class Host(Stack(BaseModel)):
        __tablename__ = "native_commands_managed_host"

        @GET("", auth=False)
        def manage(self) -> dict[str, bool]:
            return {"ok": True}

    return Stackemic(
        "native-commands-managed-host",
        stacks=[Host],
        database=testing_database_for([Host]),
        adapters=[TyperAdapter()],
    )


def test_cli_command_normalizes_and_validates_path_and_handler():
    def status() -> dict[str, bool]:
        """Show status."""
        return {"ok": True}

    (command,) = compile_local_commands(
        {"integrations status": {"handler": status, "read_only": True}}
    )
    assert (
        command.path,
        command.handler,
        command.description,
        command.output,
        command.read_only,
    ) == (("integrations", "status"), status, "Show status.", "json", True)
    for path in ("", " integrations", "integrations  status", "integrations Not-Valid", "x\ty"):
        with pytest.raises(ValueError):
            compile_local_commands({path: status})
    with pytest.raises(TypeError, match="callable"):
        compile_local_commands({"status": {"handler": "not-callable"}})


@pytest.mark.parametrize(
    "declaration",
    [
        {"handler": lambda: None, "unknown": 1},
        {"description": "missing handler"},
        {"handler": lambda: None, "tags": [3]},
        {"handler": lambda: None, "description": 4},
        {"handler": lambda: None, "output": "yaml"},
        {"handler": lambda: None, "read_only": "yes"},
    ],
)
def test_cli_command_validates_metadata(declaration):
    with pytest.raises((TypeError, ValueError)):
        compile_local_commands({"status": declaration})


def test_cli_command_accepts_callable_objects():
    class Show:
        def __call__(self, value: str) -> str:
            return value

    handler = Show()
    (command,) = compile_local_commands({"show": handler})
    assert command.handler is handler


def test_cli_command_checks_the_annotations_of_callable_objects():
    class Unresolved:
        def __call__(self, value: "UnknownType") -> None:  # noqa: F821 - the case
            pass

    def show(prefix: str, value: str) -> str:
        return prefix + value

    def unresolved(prefix: str, value: "UnknownType") -> None:  # noqa: F821 - the case
        pass

    compile_local_commands({"show": partial(show, "a")})
    for handler in (Unresolved(), partial(unresolved, "a")):
        with pytest.raises(TypeError, match="unresolved type annotations"):
            compile_local_commands({"status": handler})


def test_cli_command_validates_signature_and_mapping():
    def positional(value: str, /) -> None:
        pass

    def unresolved(value: "UnknownType") -> None:  # noqa: F821 - the unresolved name is the case
        pass

    for handler in (positional, unresolved, lambda *args: None, lambda **kwargs: None):
        with pytest.raises(TypeError):
            compile_local_commands({"status": handler})
    with pytest.raises(TypeError, match="mapping"):
        compile_local_commands([lambda: None])


def test_adapter_rejects_non_command_native_values():
    with pytest.raises(TypeError):
        TyperAdapter(commands=(object(),))
    with pytest.raises(TypeError):
        TyperAdapter(app_options={"help": "obsolete"})


def test_adapter_rejects_cli_contributions():
    with pytest.raises(ValueError, match="unsupported"):
        TyperAdapter().build(_context(extensions=(object(),)))


def test_adapter_bootstrap_has_no_local_commands():
    bundle = TyperAdapter().build(_context()).target
    assert bundle.to_dict()["native_commands"] == []


def test_adapter_bootstrap_uses_owner_name_for_command_inventory():
    context = _context()
    context.bindings = SimpleNamespace(owner_app=SimpleNamespace(name="owner"))
    bundle = TyperAdapter().build(context).target
    assert bundle.application_native_commands == {"owner": ()}
    assert bundle.is_read_only(["unknown"]) is False
    assert bundle.command_category(["unknown"]) == "cli"


def test_native_command_uses_typed_handler_signature_and_json_rendering(capsys):
    calls = []

    def install(host: str, retries: int = 1) -> dict[str, object]:
        calls.append((host, retries))
        return {"host": host, "retries": retries}

    app = _app()
    app.typer.application(
        commands={"integrations install": {"handler": install, "description": "Install host."}}
    )
    assert app.cli.main(["integrations", "install", "codex", "--retries", "3"]) == 0
    assert calls == [("codex", 3)]
    assert '"host": "codex"' in capsys.readouterr().out


def test_native_command_workspace_is_scoped_to_each_invocation(tmp_path, capsys):
    observed = []

    def workspace() -> str:
        current = current_cli_workspace()
        observed.append(current)
        return str(current)

    app = _app()
    app.typer.application(commands={"workspace show": {"handler": workspace, "output": "text"}})
    for name in ("first", "second"):
        directory = tmp_path / name
        directory.mkdir()
        assert app.cli.main(["workspace", "show"], workspace=directory) == 0
    assert observed == [(tmp_path / name).resolve() for name in ("first", "second")]
    assert capsys.readouterr().out.splitlines() == list(map(str, observed))


def test_native_commands_support_arbitrary_depth_and_help(capsys):
    app = _app()
    cli = app.typer.application(
        commands={
            "admin integrations doctor": {
                "handler": lambda: "healthy",
                "description": "Diagnose host integrations.",
            }
        }
    )
    assert app.cli.main(["admin", "integrations", "doctor"]) == 0
    assert capsys.readouterr().out == "healthy\n"
    assert (
        "Diagnose host integrations."
        in CliRunner().invoke(cli, ["admin", "integrations", "doctor", "--help"]).output
    )


def test_native_command_can_return_rendered_output_with_nonzero_exit_code(capsys):
    app = _app()
    app.typer.application(
        commands={
            "integrations doctor": lambda: CliCommandResult(data={"healthy": False}, exit_code=3)
        }
    )
    assert app.cli.main(["integrations", "doctor"]) == 3
    assert '"healthy": false' in capsys.readouterr().out


def test_native_command_awaits_async_handler(capsys):
    async def status() -> dict[str, bool]:
        return {"healthy": True}

    app = _app()
    app.typer.application(commands={"integrations status": status})
    assert app.cli.main(["integrations", "status"]) == 0
    assert '"healthy": true' in capsys.readouterr().out


@pytest.mark.asyncio
async def test_native_command_awaits_async_handler_inside_running_event_loop(
    capsys, tmp_path: Path
):
    async def status() -> dict[str, object]:
        return {"healthy": True, "workspace": str(current_cli_workspace())}

    app = _app()
    app.typer.application(commands={"integrations status": status})
    assert app.cli.main(["integrations", "status"], workspace=tmp_path) == 0
    assert json.loads(capsys.readouterr().out) == {
        "healthy": True,
        "workspace": str(tmp_path.resolve()),
    }


def test_managed_route_commands_preserve_every_command_path_token():
    app = _app()
    cli = app.typer.application(
        endpoints={"Host.manage": {"command": "admin integrations host list"}}
    )
    assert CliRunner().invoke(cli, ["admin", "integrations", "host", "list"]).exit_code == 0


@pytest.mark.parametrize(
    "paths",
    [
        ("integrations status", "integrations"),
        ("integrations", "integrations status"),
    ],
)
def test_cli_adapter_rejects_prefix_native_command_collisions(paths):
    app = _app()
    with pytest.raises(ValueError, match="Conflicting CLI command"):
        app.typer.application(commands={path: lambda: None for path in paths})


def test_managed_route_command_collides_with_native_command():
    app = _app()
    with pytest.raises(ValueError, match="Conflicting CLI command"):
        app.typer.application(
            endpoints={"Host.manage": {"command": "integrations status"}},
            commands={"integrations status": lambda: None},
        )


def test_native_commands_are_discoverable_without_route_exposure():
    app = _app()
    app.typer.application(
        commands={"integrations status": {"handler": lambda: {"ok": True}, "tags": ["local"]}}
    )
    assert "integrations status" in app.cli.to_dict()["native_commands"]
    assert not any(
        row.name == "integrations status" for row in app.outputs["cli"].projection.routes
    )
    document = _cli_document(app)
    entity = next(
        entity for entity in document["entities"] if entity["name"] == "integrations status"
    )
    assert entity["origin"] == "native-local" and entity["route_id"] is None
    assert "integrations status" in entity["examples"][0]["code"]


def _cli_document(app):
    from stackemic.adapters.sdk import AdapterDocumentationContext

    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={route.id: route.id for route in app.config.iter_routes()},
        runtime_origin=None,
        plugin_applications={},
    )
    return app.outputs["cli"].documentation.project(context).document
