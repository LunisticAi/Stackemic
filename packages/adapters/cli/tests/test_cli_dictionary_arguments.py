from __future__ import annotations

import traceback
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.errors import CliInvocationError
from stackemic.adapters.cli.projection.mapping import map_endpoint_definitions
from stackemic.adapters.cli.projection.options import CLI_EXTENSION_FIELDS
from stackemic.adapters.cli.runtime.typer_app import build_typer_app
from stackemic.adapters.sdk import EndpointBindingError, resolve_endpoint_definitions
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.schema import Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for
from typer.testing import CliRunner


def _application(name: str, *stacks: type):
    return Stackemic(
        name,
        stacks=list(stacks),
        database=testing_database_for(list(stacks)),
        adapters=[StarletteAdapter(), TyperAdapter()],
    )


def _build_cli(name: str, stacks: tuple[type, ...], endpoints: dict | None):
    """Build one native CLI surface directly from resolved endpoint definitions."""
    app = _application(name, *stacks)
    ctx = SimpleNamespace(
        routes=tuple(app.config.iter_routes()),
        config=app.config,
        executor=app._executor,
        bindings=SimpleNamespace(owner_app=app),
    )
    resolved = resolve_endpoint_definitions(
        ctx,
        endpoints,
        interface="cli",
        surface_name=name,
        extension_fields=CLI_EXTENSION_FIELDS,
    )
    mappings = map_endpoint_definitions(resolved, surface_name=name)
    return app, build_typer_app(
        mappings,
        ctx,
        typer_app_name=name,
        native_options={"managed_output": True},
    )


def test_public_alias_renames_cli_flag_and_binds_original_name() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_alias_users"

        @GET("", auth=False)
        def greet(self, name: str) -> dict[str, str]:
            return {"greeting": f"hi {name}"}

    app, cli = _build_cli(
        "cli-dict-args-alias",
        (User,),
        {"User.greet": {"name": "greet", "arguments": {"name": {"name": "person"}}}},
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["greet", "--help"])
    result = runner.invoke(cli, ["greet", "--person", "Ada"])

    assert "--person" in help_result.output
    assert "--name" not in help_result.output
    assert result.exit_code == 0, result.output
    assert '"greeting": "hi Ada"' in result.output


def test_exposed_default_override_supplies_value_without_a_flag() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_default_users"

        @GET("", auth=False)
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    app, cli = _build_cli(
        "cli-dict-args-default",
        (User,),
        {"User.list": {"name": "list", "arguments": {"limit": {"default": 3}}}},
    )
    runner = CliRunner()

    omitted = runner.invoke(cli, ["list"])
    explicit = runner.invoke(cli, ["list", "--limit", "5"])

    assert omitted.exit_code == 0, omitted.output
    assert '"limit": 3' in omitted.output
    assert explicit.exit_code == 0, explicit.output
    assert '"limit": 5' in explicit.output


def test_path_argument_default_remains_positional_and_optional() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_path_default_users"

        @GET("{user_id}", auth=False)
        def read(self, user_id: int) -> dict[str, int]:
            return {"user_id": user_id}

    _required_app, required_cli = _build_cli(
        "cli-dict-args-required-path",
        (User,),
        {"User.read": {"name": "read"}},
    )
    _default_app, default_cli = _build_cli(
        "cli-dict-args-default-path",
        (User,),
        {
            "User.read": {
                "name": "read",
                "arguments": {"user_id": {"default": 3}},
            }
        },
    )
    runner = CliRunner()

    missing = runner.invoke(required_cli, ["read"])
    omitted = runner.invoke(default_cli, ["read"])
    explicit = runner.invoke(default_cli, ["read", "5"])
    help_result = runner.invoke(default_cli, ["read", "--help"])

    assert missing.exit_code != 0
    assert omitted.exit_code == 0, omitted.output
    assert '"user_id": 3' in omitted.output
    assert explicit.exit_code == 0, explicit.output
    assert '"user_id": 5' in explicit.output
    assert "--user-id" not in help_result.output

    route = next(
        route for route in _default_app.config.iter_routes() if route.method_name == "read"
    )
    assert route.path.endswith("/{user_id}")
    with LifespanTestClient(_default_app.app) as client:
        missing_http = client.get(route.path.removesuffix("/{user_id}"))
        explicit_http = client.get(route.path.replace("{user_id}", "5"))
    assert missing_http.status_code == 404
    assert explicit_http.status_code == 200
    assert explicit_http.json() == {"user_id": 5}


def test_inherited_python_default_applies_without_authoring() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_inherited_users"

        @GET("", auth=False)
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    app, cli = _build_cli("cli-dict-args-inherited", (User,), None)

    result = CliRunner().invoke(cli, ["user", "list"])

    assert result.exit_code == 0, result.output
    assert '"limit": 1' in result.output


def test_hidden_argument_binds_constant_and_stays_out_of_help() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_hidden_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            return {"query": query, "tenant_id": tenant_id}

    app, cli = _build_cli(
        "cli-dict-args-hidden",
        (User,),
        {
            "User.lookup": {
                "name": "lookup",
                "arguments": {"tenant_id": {"hidden": True, "default": 7}},
            }
        },
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["lookup", "--help"])
    result = runner.invoke(cli, ["lookup", "--query", "Ada"])
    override = runner.invoke(cli, ["lookup", "--query", "Ada", "--tenant-id", "9"])

    assert help_result.exit_code == 0
    assert "tenant" not in help_result.output.lower()
    assert result.exit_code == 0, result.output
    assert '"tenant_id": 7' in result.output
    assert override.exit_code != 0


def test_hidden_factory_runs_once_per_call_and_validates_results() -> None:
    calls: list[int] = []

    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_factory_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            return {"query": query, "tenant_id": tenant_id}

    def factory() -> object:
        calls.append(1)
        return "7"

    app, cli = _build_cli(
        "cli-dict-args-factory",
        (User,),
        {
            "User.lookup": {
                "name": "lookup",
                "arguments": {"tenant_id": {"hidden": True, "default_factory": factory}},
            }
        },
    )
    runner = CliRunner()

    first = runner.invoke(cli, ["lookup", "--query", "Ada"])
    second = runner.invoke(cli, ["lookup", "--query", "Bob"])

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert '"tenant_id": 7' in first.output
    assert '"tenant_id": 7' in second.output
    assert calls == [1, 1]


@pytest.mark.parametrize("error_type", [ValueError, EndpointBindingError])
def test_cli_binding_error_hides_factory_secret_and_chain(caplog, error_type) -> None:
    calls: list[int] = []
    secret = f"cli-factory-secret-{error_type.__name__}-6408"
    cause_secret = f"cli-factory-cause-{error_type.__name__}-7441"

    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_factory_secret_users"

        @GET("", auth=False)
        def lookup(self, tenant_id: int) -> dict[str, int]:
            calls.append(tenant_id)
            return {"tenant_id": tenant_id}

    def boom() -> int:
        try:
            raise RuntimeError(cause_secret)
        except RuntimeError as exc:
            raise error_type(secret) from exc

    _app, cli = _build_cli(
        "cli-dict-args-factory-secret",
        (User,),
        {
            "User.lookup": {
                "name": "lookup",
                "arguments": {"tenant_id": {"hidden": True, "default_factory": boom}},
            }
        },
    )

    result = CliRunner().invoke(cli, ["lookup"])

    assert result.exit_code != 0
    rendered = result.output
    if result.exception is not None:
        rendered += "".join(
            traceback.format_exception(
                type(result.exception), result.exception, result.exception.__traceback__
            )
        )
    assert "Hidden value factory failed for argument 'tenant_id'." in rendered
    assert isinstance(result.exception, CliInvocationError)
    assert result.exception.status == 422
    assert result.exception.code == "invalid_cli_arguments"
    assert secret not in rendered
    assert cause_secret not in rendered
    assert secret not in caplog.text
    assert cause_secret not in caplog.text
    assert calls == []


def test_native_omission_isolates_exposed_mutable_default() -> None:
    authored_default: list[str] = []

    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_exposed_mutable_users"

        @GET("", auth=False)
        def add(self, item: str, tags: list[str]) -> dict[str, list[str]]:
            tags.append(item)
            return {"tags": tags}

    _app, cli = _build_cli(
        "cli-dict-args-exposed-mutable",
        (User,),
        {
            "User.add": {
                "name": "add",
                "arguments": {"tags": {"default": authored_default}},
            }
        },
    )
    authored_default.append("author-change")
    runner = CliRunner()

    first = runner.invoke(cli, ["add", "--item", "first"])
    second = runner.invoke(cli, ["add", "--item", "second"])

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert '"first"' in first.output
    assert '"second"' in second.output
    assert '"author-change"' not in first.output
    assert '"author-change"' not in second.output
    assert '"first"' not in second.output


def test_hidden_mutable_constants_are_copied_per_call() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_mutable_users"

        @GET("", auth=False)
        def add(self, item: str, basket: list[str]) -> dict[str, list[str]]:
            basket.append(item)
            return {"basket": basket}

    app, cli = _build_cli(
        "cli-dict-args-mutable",
        (User,),
        {
            "User.add": {
                "name": "add",
                "arguments": {"basket": {"hidden": True, "default": []}},
            }
        },
    )
    runner = CliRunner()

    first = runner.invoke(cli, ["add", "--item", "a"])
    second = runner.invoke(cli, ["add", "--item", "b"])

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert '"a"' in first.output
    assert '"b"' in second.output
    assert '"a"' not in second.output


def test_structured_input_keeps_existing_coercion_path() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_structured_users"

        @GET("", auth=False)
        def tag(self, tags: list[str]) -> dict[str, list[str]]:
            return {"tags": tags}

    app, cli = _build_cli(
        "cli-dict-args-structured",
        (User,),
        {"User.tag": {"name": "tag"}},
    )

    result = CliRunner().invoke(cli, ["tag", "--tags", "a", "--tags", "b"])

    assert result.exit_code == 0, result.output
    assert '"tags": [' in result.output
    assert '"a"' in result.output
    assert '"b"' in result.output


def test_help_renders_inherited_summary_and_description() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_help_users"

        @GET("", auth=False)
        def list(self, limit: int = 1) -> dict[str, int]:
            """List users.

            Longer guidance paragraph.
            """

    app, cli = _build_cli("cli-dict-args-help", (User,), None)

    result = CliRunner().invoke(cli, ["user", "list", "--help"])

    assert result.exit_code == 0
    assert "List users." in result.output
    assert "Longer guidance paragraph." in result.output


def test_cli_parameter_flags_shape_native_presentation() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_flags_users"

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    app, cli = _build_cli(
        "cli-dict-args-flags",
        (User,),
        {
            "User.post": {
                "name": "post",
                "arguments": {"title": {"flags": ["--title", "-t"]}},
            }
        },
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["post", "--help"])
    result = runner.invoke(cli, ["post", "-t", "Report"])

    assert "-t" in help_result.output
    assert result.exit_code == 0, result.output
    assert '"title": "Report"' in result.output


def test_transport_options_for_hidden_arguments_are_rejected() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_hidden_transport_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            return {"query": query, "tenant_id": tenant_id}

    with pytest.raises(ValueError, match="hidden"):
        _build_cli(
            "cli-dict-args-hidden-transport",
            (User,),
            {
                "User.lookup": {
                    "arguments": {
                        "tenant_id": {"hidden": True, "default": 7, "positional": True},
                    },
                }
            },
        )


def test_unknown_cli_parameter_names_are_rejected() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_unknown_param_users"

        @GET("", auth=False)
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    with pytest.raises(ValueError, match="unknown argument 'missing'"):
        _build_cli(
            "cli-dict-args-unknown-param",
            (User,),
            {
                "User.list": {
                    "arguments": {"missing": {"flags": ["--missing"]}},
                }
            },
        )


def test_protected_and_unexpected_keys_fail_as_invocation_errors() -> None:
    calls: list[int] = []

    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_protected_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            return {"query": query, "tenant_id": tenant_id}

    app, cli = _build_cli(
        "cli-dict-args-protected",
        (User,),
        {
            "User.lookup": {
                "name": "lookup",
                "arguments": {
                    "tenant_id": {
                        "hidden": True,
                        "default_factory": lambda: calls.append(1) or 7,
                    },
                },
            }
        },
    )
    callback = cli.registered_commands[0].callback

    with pytest.raises(CliInvocationError, match="protected hidden argument 'tenant_id'"):
        callback(
            _stackemic_context=SimpleNamespace(obj=None),
            _stackemic_output=None,
            query="Ada",
            tenant_id=3,
        )
    with pytest.raises(CliInvocationError, match="unexpected input key 'unknown'"):
        callback(
            _stackemic_context=SimpleNamespace(obj=None),
            _stackemic_output=None,
            query="Ada",
            unknown="x",
        )

    assert calls == []


def test_flat_command_override_replaces_command_path() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_flat_command_users"

        @GET("", auth=False)
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    app, cli = _build_cli(
        "cli-dict-args-flat-command",
        (User,),
        {"User.list": {"name": "tasks.list", "command": "admin list"}},
    )
    runner = CliRunner()

    overridden = runner.invoke(cli, ["admin", "list"])
    logical = runner.invoke(cli, ["tasks", "list"])

    assert overridden.exit_code == 0, overridden.output
    assert '"limit": 1' in overridden.output
    assert logical.exit_code != 0


def test_wrong_transport_fields_are_rejected() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_wrong_transport_users"

        @GET("", auth=False)
        def list(self, limit: int = 1) -> dict[str, int]:
            return {"limit": limit}

    with pytest.raises(TypeError, match="unknown option 'uri_template'"):
        _build_cli(
            "cli-dict-args-wrong-transport",
            (User,),
            {"User.list": {"uri_template": "tracker://tasks/{task_id}"}},
        )


def test_flags_with_positional_true_are_rejected() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_conflicting_flags_users"

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    with pytest.raises(ValueError, match="flags"):
        _build_cli(
            "cli-dict-args-conflicting-flags",
            (User,),
            {
                "User.post": {
                    "arguments": {"title": {"flags": ["--title"], "positional": True}},
                }
            },
        )


def test_invalid_flags_are_rejected() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_invalid_flags_users"

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    for bad_flags in ("--title", [], ["--title", ""]):
        with pytest.raises(TypeError, match="flags"):
            _build_cli(
                "cli-dict-args-invalid-flags",
                (User,),
                {"User.post": {"arguments": {"title": {"flags": bad_flags}}}},
            )


def test_reserved_native_argument_fields_are_rejected() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_reserved_native_users"

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    for reserved in ("parser", "click_type", "type", "callback"):
        with pytest.raises(TypeError, match="resolved argument contract"):
            _build_cli(
                "cli-dict-args-reserved-native",
                (User,),
                {"User.post": {"arguments": {"title": {reserved: str}}}},
            )


def test_argument_level_help_is_rejected_in_favor_of_description() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_argument_help_users"

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    with pytest.raises(TypeError, match="description"):
        _build_cli(
            "cli-dict-args-argument-help",
            (User,),
            {"User.post": {"arguments": {"title": {"help": "Title help"}}}},
        )


def test_string_selector_renders_field_doc_as_argument_help() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_field_doc_tasks"

        title: Mapped[str] = mapped_column(String(200), doc="Canonical task title.")

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    app, cli = _build_cli("cli-dict-args-field-doc", (Task,), "Task.post")
    runner = CliRunner()

    help_result = runner.invoke(cli, ["task", "post", "--help"])
    result = runner.invoke(cli, ["task", "post", "--title", "Report"])

    assert help_result.exit_code == 0
    assert "Canonical task title." in help_result.output
    assert result.exit_code == 0, result.output
    assert '"title": "Report"' in result.output


def test_string_selector_renders_endpoint_args_doc_as_argument_help() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_endpoint_doc_tasks"

        @GET("", auth=False)
        def list(self, done: bool = False) -> dict[str, bool]:
            """List tasks.

            Return every visible task summary.

            Args:
                done: Filter by completion state.
            """

            return {"done": done}

    app, cli = _build_cli("cli-dict-args-endpoint-doc", (Task,), "Task.list")
    runner = CliRunner()

    help_result = runner.invoke(cli, ["task", "list", "--help"])

    assert help_result.exit_code == 0
    assert "List tasks." in help_result.output
    assert "Filter by completion state." in help_result.output


def test_alias_renders_inherited_field_doc_under_public_name() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_alias_doc_tasks"

        title: Mapped[str] = mapped_column(String(200), doc="Canonical task title.")

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    app, cli = _build_cli(
        "cli-dict-args-alias-doc",
        (Task,),
        {"Task.post": {"name": "post", "arguments": {"title": {"name": "heading"}}}},
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["post", "--help"])
    result = runner.invoke(cli, ["post", "--heading", "Report"])

    assert "--heading" in help_result.output
    assert "--title" not in help_result.output
    assert "Canonical task title." in help_result.output
    assert result.exit_code == 0, result.output
    assert '"title": "Report"' in result.output


def test_explicit_null_description_suppresses_inherited_field_doc() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_suppressed_doc_tasks"

        title: Mapped[str] = mapped_column(String(200), doc="Canonical task title.")

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    app, cli = _build_cli(
        "cli-dict-args-suppressed-doc",
        (Task,),
        {"Task.post": {"name": "post", "arguments": {"title": {"description": None}}}},
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["post", "--help"])

    assert help_result.exit_code == 0
    assert "Canonical task title." not in help_result.output


def test_explicit_description_overrides_inherited_field_doc() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_override_doc_tasks"

        @GET("state", auth=False)
        def get(self) -> dict[str, str]:
            return {"state": "ok"}

        @GET("", auth=False)
        def post(self, title: str) -> dict[str, str]:
            return {"title": title}

    app, cli = _build_cli(
        "cli-dict-args-override-doc",
        (Task,),
        [
            "Task.get",
            {
                "Task.post": {
                    "name": "post",
                    "arguments": {"title": {"description": "Authored title help."}},
                },
            },
        ],
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["post", "--help"])
    result = runner.invoke(cli, ["post", "--title", "Report"])

    assert "Authored title help." in help_result.output
    assert "Canonical task title." not in help_result.output
    assert result.exit_code == 0, result.output
    assert '"title": "Report"' in result.output


def test_hidden_argument_docs_stay_out_of_help() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "cli_dict_args_hidden_doc_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            """Look up a user.

            Args:
                tenant_id: Internal tenant scope.
            """

            return {"query": query, "tenant_id": tenant_id}

    app, cli = _build_cli(
        "cli-dict-args-hidden-doc",
        (User,),
        {
            "User.lookup": {
                "name": "lookup",
                "arguments": {"tenant_id": {"hidden": True, "default": 7}},
            }
        },
    )
    runner = CliRunner()

    help_result = runner.invoke(cli, ["lookup", "--help"])

    assert help_result.exit_code == 0
    assert "tenant" not in help_result.output.lower()
    assert "Internal tenant scope." not in help_result.output
