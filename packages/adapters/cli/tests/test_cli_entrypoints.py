from __future__ import annotations

import pytest
import typer
from stackemic import GET, BaseModel, DownloadFile, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.command import compile_local_commands
from stackemic.adapters.cli.runtime.typer_app import build_typer_app
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from typer.testing import CliRunner


def test_documentation_matches_named_native_command_tree() -> None:
    import tomllib
    from pathlib import Path

    from stackemic.adapters.cli.documentation import PACKAGE_REQUIREMENTS, create_documentation
    from stackemic.adapters.sdk import AdapterDocumentationContext, validate_adapter_documentation
    from typer.main import get_command

    calls = []

    def dynamic_default():
        calls.append("default")
        return "value"

    def local(value: str = typer.Option(default_factory=dynamic_default), loud: bool = False):
        calls.append("handler")

    class Task(Stack(BaseModel)):
        __tablename__ = "cli_documentation_task"

        @GET("", auth=False)
        def read(self, item_id: str) -> dict[str, str]:
            raise AssertionError("Documentation cannot execute endpoints")

    app = Stackemic(
        "cli-documentation",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter()],
    )
    output = app.outputs["cli"]
    contribution = create_documentation(output.context, output.target)
    first = app.typer.application(
        "first", endpoints=["Task.read"], commands={"local show": local}, command_name="operator"
    )
    app.typer.application("second", endpoints=["Task.read"])
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={r.id: "endpoint" for r in app.config.iter_routes()},
        runtime_origin=None,
        plugin_applications={},
    )
    document = validate_adapter_documentation(
        contribution.project(context).document,
        output_name="cli",
        adapter_name="cli",
        route_endpoint_ids=context.route_endpoint_ids,
        plugin_ids=(),
    )
    assert calls == []
    first_surface = next(s for s in document["surfaces"] if s["name"] == "first")
    entities = [e for e in document["entities"] if e["surface_id"] == first_surface["id"]]
    assert {e["origin"] for e in entities} == {"endpoint", "native-local"}
    local_entity = next(e for e in entities if e["origin"] == "native-local")
    assert local_entity["route_id"] is None
    native_command = get_command(first).commands["local"].commands["show"]
    parameters = local_entity["native_contract"]["parameters"]
    assert [p["name"] for p in parameters] == [p.name for p in native_command.params]
    parameter = next(p for p in parameters if p["name"] == "value")
    assert parameter["default_is_dynamic"] is True and parameter["default"] is None
    flag = next(p for p in parameters if p["name"] == "loud")
    assert flag["is_flag"] is True
    assert flag["secondary_opts"] == ["--no-loud"]
    assert all(
        example["code"].startswith("operator ") for e in entities for example in e["examples"]
    )
    assert len([e for e in document["entities"] if e["origin"] == "endpoint"]) >= 2
    assert calls == []
    dependencies = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())[
        "project"
    ]["dependencies"]
    assert {p["distribution"] + p["version_specifier"] for p in PACKAGE_REQUIREMENTS} == set(
        dependencies
    )


def test_cli_root_command_name_is_separate_from_application_identity() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_root_command_name_task"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "cli-root-command",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter()],
    )
    cli = api.typer.application("admin", endpoints=["Task.list"], command_name="storeroom")
    assert cli.info.name == "storeroom"
    assert "admin" in api.typer.names()
    assert CliRunner().invoke(cli, ["task", "list"]).exit_code == 0
    with pytest.raises(ValueError, match="command_name"):
        api.typer.application("invalid", command_name="bad command")


def test_cli_builder_extends_shared_endpoint_selection() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_extend_task"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "cli-extend",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter()],
    )
    cli = api.typer.application(
        endpoints=["Task.list"], extend={"Task.list": {"command": "tasks inspect"}}
    )
    assert CliRunner().invoke(cli, ["tasks", "inspect"]).exit_code == 0
    with pytest.raises(ValueError, match="not selected"):
        api.typer.application(
            "other", endpoints=[], extend={"Task.list": {"command": "tasks inspect"}}
        )


def test_cli_common_applies_before_extend() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_common_task"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "cli-common",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter()],
    )
    cli = api.typer.application(
        endpoints=["Task.list"],
        common={
            "Task.list": {
                "summary": "Common summary.",
                "description": "Common body.",
                "tags": ["shared"],
            }
        },
        extend={"Task.list": {"summary": "Extend summary.", "tags": ["cli"]}},
    )
    help_text = CliRunner().invoke(cli, ["task", "list", "--help"]).output
    assert "Extend summary." in help_text and "Common body." in help_text
    assert "Common summary." not in help_text
    (mapping,) = api.typer._bundle.application_mappings[api.typer.names()[0]]
    assert mapping.tags == ("shared", "cli")
    with pytest.raises(TypeError, match="native to the cli adapter"):
        api.typer.application(
            "invalid",
            endpoints=["Task.list"],
            common={"Task.list": {"command": "tasks inspect"}},
        )


def test_explicit_membership_registers_managed_endpoint_without_decorator() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_unmarked_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-unmarked",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application("support", endpoints={"User.list": {}})

    result = CliRunner().invoke(cli_app, ["user", "list"])

    assert result.exit_code == 0
    assert '"ok": true' in result.output


def test_stack_doc_inherits_root_and_group_help_without_changing_commands() -> None:
    class Task(Stack(BaseModel)):
        """Track task work.

        Shared task details.
        """

        __tablename__ = "entrypoints_cli_stack_doc_tasks"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            """List task records."""
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-stack-doc",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter()],
    )
    cli = app.typer.application()
    runner = CliRunner()
    assert "Track task work." in runner.invoke(cli, ["--help"]).output
    assert "Shared task details." in runner.invoke(cli, ["task", "--help"]).output
    assert "List task records." in runner.invoke(cli, ["task", "list", "--help"]).output
    assert runner.invoke(cli, ["task", "list"]).exit_code == 0
    assert [
        mapping.command for mapping in app.cli.application_mappings[app.cli.typer_app_name]
    ] == [("task", "list")]

    explicit = app.typer.application(
        "custom",
        help="Explicit root",
        endpoints={"Task.list": {}},
        groups={"task": {"help": "Explicit group"}},
    )
    assert "Explicit root" in runner.invoke(explicit, ["--help"]).output
    assert "Explicit group" in runner.invoke(explicit, ["task", "--help"]).output


def test_stack_doc_mixed_group_and_native_only_do_not_infer_help() -> None:
    class First(Stack(BaseModel)):
        """First owner."""

        __tablename__ = "entrypoints_cli_doc_first"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    class Second(Stack(BaseModel)):
        """Second owner."""

        __tablename__ = "entrypoints_cli_doc_second"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-mixed-doc",
        stacks=[First, Second],
        database=testing_database_for([First, Second]),
        adapters=[TyperAdapter()],
    )
    cli = app.typer.application(
        "mixed",
        endpoints={
            "First.list": {"command": "shared first"},
            "Second.list": {"command": "shared second"},
        },
    )
    runner = CliRunner()
    assert "First owner." not in runner.invoke(cli, ["shared", "--help"]).output
    assert "Second owner." not in runner.invoke(cli, ["shared", "--help"]).output
    split = app.typer.application(
        "split",
        endpoints={
            "First.list": {"command": "first list"},
            "Second.list": {"command": "second list"},
        },
    )
    assert "First owner." in runner.invoke(split, ["first", "--help"]).output
    assert "Second owner." in runner.invoke(split, ["second", "--help"]).output
    assert not isinstance(split.info.help, str)


def test_stack_doc_native_only_and_no_doc_leave_help_empty() -> None:
    from types import SimpleNamespace

    (native,) = compile_local_commands({"native inspect": lambda: "ok"})
    native_app = build_typer_app((), SimpleNamespace(config=None), native_commands=(native,))
    assert not isinstance(native_app.info.help, str)
    assert not isinstance(native_app.registered_groups[0].typer_instance.info.help, str)

    class Bare(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_no_stack_doc"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "no-stack-doc",
        stacks=[Bare],
        database=testing_database_for([Bare]),
        adapters=[TyperAdapter()],
    )
    cli = app.typer.application()
    assert not isinstance(cli.info.help, str)
    assert not isinstance(cli.registered_groups[0].typer_instance.info.help, str)


def test_stack_doc_callback_help_wins_and_native_command_blocks_group_inference() -> None:
    class Task(Stack(BaseModel)):
        """Task root summary."""

        __tablename__ = "entrypoints_cli_callback_stack_doc"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "callback-stack-doc",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter()],
    )
    cli = app.typer.application(
        "callback", callback=lambda: None, callback_options={"help": "Native callback help"}
    )
    assert "Native callback help" in CliRunner().invoke(cli, ["--help"]).output
    assert not isinstance(cli.info.help, str) or "Task root summary." not in cli.info.help

    mapping = app.cli.application_mappings["callback"]
    (native,) = compile_local_commands({"task audit": lambda: "ok"})
    mixed = build_typer_app(mapping, app.outputs["cli"].context, native_commands=(native,))
    assert not isinstance(mixed.info.help, str)
    assert not isinstance(mixed.registered_groups[0].typer_instance.info.help, str)
    assert CliRunner().invoke(mixed, ["task", "audit"]).exit_code == 0


def test_string_selection_inherits_help_and_defaults() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_string_users"

        @GET("", auth=False)
        def list(self, limit: int = 7) -> dict[str, int]:
            """List recent users."""
            return {"limit": limit}

    app = Stackemic(
        "entrypoints-cli-string",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application("support", endpoints=["User.list"])

    result = CliRunner().invoke(cli_app, ["user", "list"])
    assert result.exit_code == 0
    assert '"limit": 7' in result.output
    help_result = CliRunner().invoke(cli_app, ["user", "list", "--help"])
    assert help_result.exit_code == 0
    assert "List recent users." in help_result.output


def test_obsolete_nested_cli_endpoint_definitions_fail() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_nested_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-nested",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    projection = app.outputs["cli"].projection

    with pytest.raises(TypeError, match="unknown option 'adapters'"):
        app.typer.application(
            "legacy",
            endpoints={"User.list": {"adapters": {"cli": {"name": "show"}}}},
        )

    assert "legacy" not in app.typer.names()
    assert app.outputs["cli"].projection == projection


def test_omitted_cli_membership_projects_all_endpoints_and_inherits_app_name() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_omitted_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

        @GET("hidden", auth=False)
        def hidden(self) -> dict[str, bool]:
            return {"hidden": True}

    app = Stackemic(
        "entrypoints-cli-omitted",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application()
    listed = CliRunner().invoke(cli_app, ["user", "list"])
    hidden = CliRunner().invoke(cli_app, ["user", "hidden"])

    assert cli_app.info.name == "entrypoints-cli-omitted"
    assert listed.exit_code == 0
    assert '"ok": true' in listed.output
    assert hidden.exit_code == 0
    assert '"hidden": true' in hidden.output
    assert tuple(app.cli.application_mappings) == ("entrypoints-cli-omitted",)
    exported = tuple(app._adapter_applications.values())
    assert len(exported) == 1
    assert exported[0].target is cli_app
    assert exported[0].interface_name == "cli"


def test_omitted_cli_membership_without_managed_endpoints_is_empty() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_no_endpoints_users"

    app = Stackemic(
        "entrypoints-cli-no-endpoints",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application()

    assert cli_app.registered_commands == []
    assert cli_app.registered_groups == []
    assert app.cli.application_mappings["entrypoints-cli-no-endpoints"] == ()


def test_explicit_empty_cli_stack_membership_publishes_no_commands() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_empty_stack_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-empty-stack",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application("empty", endpoints=[])

    assert cli_app.registered_commands == []
    assert cli_app.registered_groups == []
    assert app.cli.application_mappings["empty"] == ()


def test_explicit_empty_endpoint_membership_publishes_no_commands() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_empty_endpoints_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-empty-endpoints",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application("empty", endpoints={})

    assert cli_app.registered_commands == []
    assert cli_app.registered_groups == []
    assert app.cli.application_mappings["empty"] == ()


def test_explicit_typer_name_overrides_parent_name() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_named_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-parent",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application("operator")

    assert cli_app.info.name == "operator"
    assert app.typer.names() == ("entrypoints-cli-parent", "operator")


def test_bound_application_uses_managed_runtime() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    cli_app = app.typer.application(
        "support",
        endpoints={"User.list": {"name": "show", "description": "Show users"}},
    )

    result = CliRunner().invoke(cli_app, ["show"])

    assert result.exit_code == 0
    assert '"ok": true' in result.output
    assert app.outputs["cli"].context.executor is app._executor


def test_cli_endpoint_help_is_rejected_before_publication() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_retired_endpoint_help"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "no-endpoint-help",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    projection = app.outputs["cli"].projection
    with pytest.raises(TypeError, match="unknown option 'help'"):
        app.typer.application("invalid", endpoints={"User.list": {"help": "obsolete"}})
    assert "invalid" not in app.typer.names()
    assert app.outputs["cli"].projection == projection


def test_native_typer_runner_leases_application_lifespan_for_callbacks_and_commands() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_native_lifespan_users"

        @GET("", auth=False)
        def active(self) -> dict[str, bool]:
            return {"active": bool(app.runtime_state.lifespan_active)}

    app = Stackemic(
        "entrypoints-cli-native-lifespan",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    callback_states: list[bool] = []

    def callback() -> None:
        callback_states.append(bool(app.runtime_state.lifespan_active))

    cli_app = app.typer.application(
        "support",
        endpoints={"User.active": {"name": "active"}},
        callback=callback,
    )

    result = CliRunner().invoke(cli_app, ["active"])

    assert result.exit_code == 0, result.output
    assert '"active": true' in result.output
    assert callback_states == [True]
    assert app.runtime_state.lifespan_active is False


def test_native_typer_runner_composes_lifespan_with_custom_group_class() -> None:
    invocations: list[str] = []

    class TrackingGroup(typer.core.TyperGroup):
        def invoke(self, ctx):
            invocations.append("custom")
            return super().invoke(ctx)

    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_custom_group_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-custom-group",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    cli_app = app.typer.application(
        "support",
        endpoints={"User.list": {"name": "show"}},
        cls=TrackingGroup,
    )

    result = CliRunner().invoke(cli_app, ["show"])

    assert result.exit_code == 0, result.output
    assert '"ok": true' in result.output
    assert invocations == ["custom"]


def test_native_typer_runner_composes_callback_cls_with_lifespan() -> None:
    invocations: list[str] = []

    class TrackingGroup(typer.core.TyperGroup):
        def invoke(self, ctx):
            invocations.append("custom")
            return super().invoke(ctx)

    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_callback_group_users"

        @GET("", auth=False)
        def active(self) -> dict[str, bool]:
            return {"active": bool(app.runtime_state.lifespan_active)}

    app = Stackemic(
        "entrypoints-cli-callback-group",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    cli_app = app.typer.application(
        "support",
        endpoints={"User.active": {"name": "active"}},
        callback_options={"cls": TrackingGroup},
    )

    result = CliRunner().invoke(cli_app, ["active"])

    assert result.exit_code == 0, result.output
    assert '"active": true' in result.output
    assert invocations == ["custom"]
    assert app.runtime_state.lifespan_active is False


def test_explicit_cli_membership_on_default_application() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_default_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-default",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application(endpoints={"User.list": {}})

    result = CliRunner().invoke(cli_app, ["user", "list"])

    assert result.exit_code == 0
    assert '"ok": true' in result.output


def test_application_rejects_framework_owned_managed_output_option() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_reserved_option_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-reserved-option",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    with pytest.raises(ValueError, match="managed_output.*framework-owned"):
        app.typer.application("invalid", managed_output=False)


def test_native_typer_callback_and_parameter_option_are_observable() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_native_cli_users"

        @GET("")
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    app = Stackemic(
        "entrypoints-native-cli",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    calls: list[str] = []

    def callback() -> None:
        calls.append("callback")

    cli_app = app.typer.application(
        "native",
        endpoints={
            "User.list": {
                "name": "search",
                "description": "Search users",
                "arguments": {"limit": {"default": 3, "flags": ["--limit"]}},
            }
        },
        callback=callback,
    )

    result = CliRunner().invoke(cli_app, ["search", "--help"])

    assert result.exit_code == 0
    assert "--limit" in result.output
    assert "Search users" in result.output
    assert calls == ["callback"]


def test_explicit_default_membership_replaces_boot_projection_and_catalogs_named_apps() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_exhaustive_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-exhaustive",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    app.typer.application(endpoints={"User.list": {}})
    support = app.typer.application("support", endpoints=[])
    result = CliRunner().invoke(support, ["user", "list"])

    assert result.exit_code != 0
    catalog = app.cli.to_dict()
    assert catalog["application_commands"]["support"] == []
    assert "user list" in catalog["application_commands"]["entrypoints-cli-exhaustive"]


def test_named_application_documentation_example_selects_application() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_devtools_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-devtools",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    app.typer.application("support", endpoints={"User.list": {}})

    document = _cli_document(app)
    surface = next(surface for surface in document["surfaces"] if surface["name"] == "support")
    entity = next(
        entity for entity in document["entities"] if entity["surface_id"] == surface["id"]
    )
    assert entity["examples"][0]["code"].endswith("user list")
    assert entity["examples"][0]["code"].startswith(
        surface["transports"][0]["command_template"] + " "
    )


def test_default_application_documentation_example_selects_application_when_named_apps_exist() -> (
    None
):
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_default_devtools_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-default-devtools",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    app.typer.application(endpoints={"User.list": {}})
    app.typer.application("support", endpoints=[])

    document = _cli_document(app)
    surface = next(
        surface
        for surface in document["surfaces"]
        if surface["name"] == "entrypoints-cli-default-devtools"
    )
    entity = next(
        entity for entity in document["entities"] if entity["surface_id"] == surface["id"]
    )
    assert entity["examples"][0]["code"].endswith("user list")
    assert entity["examples"][0]["code"].startswith(
        surface["transports"][0]["command_template"] + " "
    )


def test_named_application_documentation_example_quotes_each_command_token() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_quoted_devtools_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-quoted-devtools",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    app.typer.application(
        "support",
        endpoints={
            "User.list": {"command": "show; echo unsafe", "group": "user"},
        },
    )

    document = _cli_document(app)
    surface = next(surface for surface in document["surfaces"] if surface["name"] == "support")
    entity = next(
        entity for entity in document["entities"] if entity["surface_id"] == surface["id"]
    )
    assert entity["examples"][0]["code"].endswith("'show;' echo unsafe")
    assert entity["examples"][0]["code"].startswith(
        surface["transports"][0]["command_template"] + " "
    )


def test_parameter_options_must_match_endpoint_signature() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_parameter_options_users"

        @GET("")
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    app = Stackemic(
        "entrypoints-cli-parameter-options",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    with pytest.raises(ValueError, match="unknown argument"):
        app.typer.application(
            "invalid",
            endpoints={
                "User.list": {"arguments": {"missing": {"flags": ["--missing"]}}},
            },
        )


def test_cli_stack_membership_and_endpoint_overrides_form_an_explicit_union() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_stack_users"

        @GET("", auth=False)
        def list(self) -> dict[str, str]:
            return {"surface": "users"}

    class Order(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_stack_orders"

        @GET("", auth=False)
        def list(self) -> dict[str, str]:
            return {"surface": "orders"}

    app = Stackemic(
        "entrypoints-cli-stack-membership",
        stacks=[User, Order],
        database=testing_database_for([User, Order]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application(
        "support",
        endpoints=["User.*", {"User.list": {"name": "people"}}, {"Order.list": {"name": "orders"}}],
    )

    runner = CliRunner()
    assert runner.invoke(cli_app, ["people"]).exit_code == 0
    assert runner.invoke(cli_app, ["orders"]).exit_code == 0
    assert {mapping.command for mapping in app.cli.application_mappings["support"]} == {
        ("people",),
        ("orders",),
    }


def test_all_routes_with_one_renamed_cli_endpoint() -> None:
    app, _ = _multi_surface_app("cli-wildcard-rename")
    cli = app.typer.application(endpoints=["*", {"User.list": {"name": "show"}}])
    result = CliRunner().invoke(cli, ["show"])
    assert result.exit_code == 0, result.output
    assert '"limit": 7' in result.output
    with pytest.raises(TypeError, match="stacks.*removed"):
        app.typer.application("obsolete", stacks=["User"])
    assert "obsolete" not in app.typer.names()


def test_cli_rejects_repeated_endpoint_selectors_before_publication() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_repeated_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    app = Stackemic(
        "entrypoints-cli-repeated",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    projection = app.outputs["cli"].projection

    with pytest.raises(ValueError, match="Duplicate cli endpoint selector"):
        app.typer.application("repeated", endpoints=["User.list", "User.list"])

    assert "repeated" not in app.typer.names()
    assert app.outputs["cli"].projection == projection


def test_cli_rejects_removed_selector_input_forms() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_removed_forms_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    app = Stackemic(
        "entrypoints-cli-removed-forms",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    projection = app.outputs["cli"].projection

    with pytest.raises(TypeError, match="endpoint list entries must be selector strings"):
        app.typer.application("bad-list", endpoints=[User.list])
    with pytest.raises(TypeError, match="endpoints must be a selector string"):
        app.typer.application("bad-callable", endpoints=User.list)
    with pytest.raises(TypeError, match="endpoints must be a selector string"):
        app.typer.application("bad-set", endpoints={"User.list"})

    assert app.outputs["cli"].projection == projection
    assert not {"bad-list", "bad-callable", "bad-set"} & set(app.typer.names())


def test_cli_rejects_websocket_routes_before_publication() -> None:
    class Events(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_websocket_events"

        @WEBSOCKET("stream")
        async def stream(self, websocket: WebSocketConnection) -> None:
            await websocket.close()

    app = Stackemic(
        "entrypoints-cli-websocket",
        stacks=[Events],
        database=testing_database_for([Events]),
        adapters=[TyperAdapter()],
    )
    projection = app.outputs["cli"].projection

    with pytest.raises(ValueError, match="cannot select WebSocket route"):
        app.typer.application("events")

    assert "events" not in app.typer.names()
    assert app.outputs["cli"].projection == projection


def test_cli_rejects_file_routes_before_publication() -> None:
    class Renders(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_file_renders"

        @GET("artifact")
        def artifact(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"mp4", filename="deck.mp4")

    app = Stackemic(
        "entrypoints-cli-file",
        stacks=[Renders],
        database=testing_database_for([Renders]),
        adapters=[TyperAdapter()],
    )
    projection = app.outputs["cli"].projection

    with pytest.raises(ValueError, match="cannot select file route"):
        app.typer.application("renders")

    assert "renders" not in app.typer.names()
    assert app.outputs["cli"].projection == projection


def test_cli_stack_membership_rejects_unknown_or_ambiguous_names() -> None:
    class First(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_stack_first"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    class Second(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_stack_second"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    First.__name__ = "Shared"
    Second.__name__ = "Shared"
    app = Stackemic(
        "entrypoints-cli-stack-errors",
        stacks=[First, Second],
        database=testing_database_for([First, Second]),
        adapters=[TyperAdapter()],
    )

    with pytest.raises(ValueError, match="Unknown cli surface .* Stack or Factory selector"):
        app.typer.application("missing", endpoints="absent.*")
    with pytest.raises(ValueError, match="Ambiguous cli surface .* selector .*; it names Stack"):
        app.typer.application("ambiguous", endpoints="Shared.*")


def test_cli_hidden_arguments_bind_constants_and_factories_without_exposing_flags() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_hidden_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            return {"query": query, "tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-cli-hidden",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    factory_calls: list[str] = []
    cli_app = app.typer.application(
        "support",
        endpoints={
            "User.lookup": {
                "name": "lookup",
                "arguments": {
                    "tenant_id": {
                        "hidden": True,
                        "default_factory": lambda: factory_calls.append("called") or "7",
                    },
                },
            }
        },
    )

    runner = CliRunner()
    help_result = runner.invoke(cli_app, ["lookup", "--help"])
    assert help_result.exit_code == 0
    assert "tenant" not in help_result.output.lower()
    result = runner.invoke(cli_app, ["lookup", "--query", "Ada"])
    assert result.exit_code == 0, result.output
    assert '"tenant_id": 7' in result.output
    assert factory_calls == ["called"]
    override = runner.invoke(cli_app, ["lookup", "--query", "Ada", "--tenant-id", "9"])
    assert override.exit_code != 0


def test_cli_hidden_constant_is_validated_before_publication() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_hidden_invalid_users"

        @GET("")
        def lookup(self, tenant_id: int) -> dict[str, int]:
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-cli-hidden-invalid",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    with pytest.raises(ValueError, match="Invalid default for argument 'tenant_id'"):
        app.typer.application(
            "invalid",
            endpoints={
                "User.lookup": {
                    "arguments": {"tenant_id": {"hidden": True, "default": "not-an-integer"}},
                }
            },
        )
    assert "invalid" not in app.typer.names()


def test_cli_hidden_factory_contract_rejects_arguments_and_async_factories() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_hidden_factory_contract_users"

        @GET("")
        def lookup(self, tenant_id: int) -> dict[str, int]:
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-cli-hidden-factory-contract",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    async def async_factory() -> int:
        return 7

    async def async_generator_factory():
        yield 7

    class AsyncCallable:
        async def __call__(self) -> int:
            return 7

    hidden = {"hidden": True, "default_factory": None}
    for factory, match in (
        (lambda required: required, "accept zero arguments"),
        (async_factory, "must be synchronous"),
        (async_generator_factory, "must be synchronous"),
        (AsyncCallable(), "must be synchronous"),
    ):
        options = dict(hidden, default_factory=factory)
        with pytest.raises(TypeError, match=match):
            app.typer.application(
                "invalid",
                endpoints={"User.lookup": {"arguments": {"tenant_id": options}}},
            )
        assert "invalid" not in app.typer.names()


def test_cli_hidden_factory_rejects_awaitable_results_before_endpoint_invocation() -> None:
    calls: list[str] = []

    class AwaitableValue:
        def __await__(self):
            yield
            return 7

    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_hidden_awaitable_users"

        @GET("", auth=False)
        def lookup(self, tenant_id: int) -> dict[str, int]:
            calls.append("endpoint")
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-cli-hidden-awaitable",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    cli_app = app.typer.application(
        "support",
        endpoints={
            "User.lookup": {
                "arguments": {"tenant_id": {"hidden": True, "default_factory": AwaitableValue}},
            }
        },
    )

    result = CliRunner().invoke(cli_app, ["user", "lookup"])

    assert result.exit_code != 0
    assert "must return a synchronous value" in str(result.exception)
    assert calls == []


def test_cli_hidden_factory_fails_before_managed_endpoint_invocation() -> None:
    calls: list[int] = []

    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_hidden_factory_invalid_users"

        @GET("", auth=False)
        def lookup(self, tenant_id: int) -> dict[str, int]:
            calls.append(tenant_id)
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-cli-hidden-factory-invalid",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    cli_app = app.typer.application(
        "invalid",
        endpoints={
            "User.lookup": {
                "arguments": {"tenant_id": {"hidden": True, "default_factory": lambda: "invalid"}},
            }
        },
    )

    result = CliRunner().invoke(cli_app, ["user", "lookup"])

    assert result.exit_code != 0
    assert calls == []


def test_disabled_endpoints_keep_catalog_mappings_without_native_commands() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_disabled_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-disabled",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    cli_app = app.typer.application("support", endpoints={"User.list": {"enabled": False}})

    assert cli_app.registered_commands == []
    assert cli_app.registered_groups == []
    assert len(app.cli.application_mappings["support"]) == 1


def test_application_access_is_forwarded_to_managed_invocation_policy() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_access_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-access",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    app.typer.application("private", endpoints={"User.list": {}}, access="required")

    mapping = app.cli.application_mappings["private"][0]
    assert mapping.auth == "required"
    assert mapping.policy_overrides == {"auth": {"enabled": True, "required": True}}


def test_access_layers_follow_builder_then_endpoint_precedence() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_cli_endpoint_access_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-cli-endpoint-access",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )

    app.typer.application(
        "builder",
        endpoints={"User.list": {"access": "public"}},
        access="required",
    )
    app.typer.application("endpoint", endpoints={"User.list": {"access": "public"}})

    builder_mapping = app.cli.application_mappings["builder"][0]
    assert builder_mapping.auth == "required"
    assert builder_mapping.policy_overrides == {"auth": {"enabled": True, "required": True}}
    endpoint_mapping = app.cli.application_mappings["endpoint"][0]
    assert endpoint_mapping.auth == "public"
    assert endpoint_mapping.policy_overrides == {"auth": {"enabled": False, "required": False}}


def _multi_surface_app(name):
    class User(Stack(BaseModel)):
        __tablename__ = name

        @GET("", auth=False)
        def list(self, limit: int = 7) -> dict[str, int]:
            return {"limit": limit}

    return Stackemic(
        name, stacks=[User], database=testing_database_for([User]), adapters=[TyperAdapter()]
    ), User


def test_native_callback_configuration_is_observable_and_parameter_callbacks_rejected() -> None:
    app, user = _multi_surface_app("cli-native-configuration")

    cli = app.typer.application(
        endpoints={"User.list": {"name": "show"}},
        invoke_without_command=False,
        callback_options={"help": "Configured group guide"},
    )
    runner = CliRunner()
    assert "Configured group guide" in runner.invoke(cli, ["--help"]).output
    assert runner.invoke(cli, []).exit_code != 0
    result = runner.invoke(cli, ["show", "--limit", "4"])
    assert result.exit_code == 0, result.output
    assert '"limit": 4' in result.output
    assert "fastmcp" not in app.outputs

    with pytest.raises(TypeError, match="resolved argument contract"):
        app.typer.application(
            "bad",
            endpoints={
                "User.list": {"arguments": {"limit": {"callback": int}}},
            },
        )
    assert "bad" not in app.typer.names()


def test_unknown_group_configuration_is_rejected_before_publication() -> None:
    app, user = _multi_surface_app("cli-unknown-group")
    with pytest.raises(ValueError, match="unknown.*group"):
        app.typer.application(
            "bad",
            endpoints={"User.list": {"name": "show"}},
            groups={"missing": {"help": "unused"}},
        )
    assert "bad" not in app.typer.names()


def test_cli_publication_failure_rolls_back_named_application_state(monkeypatch) -> None:
    app, _user = _multi_surface_app("cli-publication-rollback")

    import stackemic.adapters.cli.runtime.entrypoints as cli_entrypoints

    def fail(*_args, **_kwargs):
        raise RuntimeError("application publication failed")

    monkeypatch.setattr(cli_entrypoints, "register_adapter_application", fail)
    default_app = app.cli.typer_app
    before_projection = app.outputs["cli"].projection
    before_commands = dict(app.cli.application_native_commands)

    with pytest.raises(RuntimeError, match="application publication failed"):
        app.typer.application(
            "broken", endpoints={"User.list": {}}, commands={"diagnose": lambda: "ok"}
        )

    assert "broken" not in app.typer.names()
    assert app.cli.typer_app is default_app
    assert tuple(app.cli.applications) == (app.cli.typer_app_name,)
    assert "broken" not in app.cli.application_mappings
    assert app.cli.application_native_commands == before_commands
    assert app.outputs["cli"].projection is before_projection
    assert "broken" not in " ".join(getattr(app, "_adapter_applications", {}))


def test_named_application_local_commands_are_isolated() -> None:
    app, _user = _multi_surface_app("cli-local-isolation")
    default = app.typer.application(commands={"configure": lambda: "configured"})
    audit = app.typer.application("audit", endpoints=[], commands={"inspect": lambda: "inspected"})
    runner = CliRunner()
    assert runner.invoke(default, ["configure"]).exit_code == 0
    assert runner.invoke(default, ["inspect"]).exit_code != 0
    assert runner.invoke(audit, ["inspect"]).exit_code == 0
    assert runner.invoke(audit, ["configure"]).exit_code != 0
    assert app.cli.to_dict()["application_commands"]["audit"] == ["inspect"]
    assert app.cli.to_dict()["native_commands"] == ["configure"]
    assert app.cli.is_read_only(["inspect"], application="audit") is False
    assert app.cli.is_read_only(["configure"], application="missing") is False
    with pytest.raises(ValueError, match=r"'missing' is not defined\. Available:.*audit"):
        app.cli.main(["configure"], application="missing")


def test_disabled_cli_projection_and_catalog_exclude_invokable_names() -> None:
    app, _user = _multi_surface_app("cli-disabled-catalog")

    cli_app = app.typer.application("support", endpoints={"User.list": {"enabled": False}})

    assert cli_app.registered_commands == []
    catalog = app.cli.to_dict()
    assert catalog["commands"] == []
    assert catalog["names"] == []
    assert catalog["route_commands"] == []
    assert catalog["application_commands"]["support"] == []
    rows = [row for row in app.outputs["cli"].projection.routes if row.kind == "command"]
    assert [row.visible for row in rows] == [False]
    assert rows[0].name == "user list"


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


def test_application_run_in_is_the_default_of_its_commands() -> None:
    class Room(Stack(BaseModel)):
        @GET("one", auth=False)
        def one(self) -> dict[str, str]:
            return {}

        @GET("two", auth=False)
        def two(self) -> dict[str, str]:
            return {}

    app = Stackemic(
        "cli-run-in",
        stacks=[Room],
        database=testing_database_for([Room]),
        adapters=[TyperAdapter()],
    )
    with pytest.raises(ValueError, match="'ops' run_in must be 'worker' or 'service'"):
        app.typer.application("ops", endpoints="*", run_in="runtime")
    app.typer.application(
        "ops", endpoints="*", extend={"Room.two": {"run_in": "worker"}}, run_in="service"
    )

    assert {m.command[-1]: m.run_in for m in app.cli.application_mappings["ops"]} == {
        "one": "service",
        "two": "worker",
    }


def test_service_command_runs_in_this_process_without_a_runtime_service() -> None:
    class Room(Stack(BaseModel)):
        @GET("one", auth=False)
        def one(self) -> dict[str, str]:
            return {"room": "one"}

    app = Stackemic(
        "cli-run-in-local",
        stacks=[Room],
        database=testing_database_for([Room]),
        adapters=[TyperAdapter()],
    )
    ops = app.typer.application("ops", endpoints="*", run_in="service")

    result = CliRunner().invoke(ops, ["room", "one"])

    assert result.exit_code == 0
    assert '"room": "one"' in result.output
