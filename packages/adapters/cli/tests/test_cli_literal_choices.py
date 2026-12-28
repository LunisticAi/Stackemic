import json
from enum import Enum
from typing import Literal, Optional

import pytest
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.errors import CliInvocationError
from stackemic.databases import SQLite
from typer.testing import CliRunner

Lane = Literal["user_facing", "developer_facing", "internal"]


class _Color(str, Enum):
    RED = "red"
    BLUE = "blue"


def _application(tmp_path, annotation, *, default=...):
    calls = []

    def launch(self, environment: annotation):
        calls.append(environment)
        return {"environment": environment}

    if default is not ...:
        launch.__defaults__ = (default,)
    handler = POST(auth=False)(launch)

    class Task(Stack(BaseModel)):
        launch = handler

    api = Stackemic(
        "cli-literal-choices",
        stacks=[Task],
        database=SQLite(),
        adapters=[TyperAdapter()],
        project_root=tmp_path,
        mode="dev",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    cli = api.typer.application(endpoints="Task.launch", access="public")
    return api, cli, calls


def _invoke(cli, *args):
    # A wide terminal keeps rich help from wrapping the choice lists.
    return CliRunner().invoke(cli, ["task", "launch", *args], env={"COLUMNS": "200"})


def test_literal_option_lists_choices_in_help(tmp_path):
    _, cli, _ = _application(tmp_path, Lane)

    result = _invoke(cli, "--help")

    assert result.exit_code == 0, result.output
    option_line = next(line for line in result.output.splitlines() if "--environment" in line)
    assert "<user_facing|developer_facing|internal>" in option_line
    assert "TEXT" not in option_line


def test_literal_option_delivers_the_raw_value(tmp_path):
    _, cli, calls = _application(tmp_path, Lane)

    result = _invoke(cli, "--environment", "internal")

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == ["internal"]
    assert type(calls[0]) is str


def test_literal_option_rejects_unknown_value_before_the_endpoint(tmp_path):
    _, cli, calls = _application(tmp_path, Lane)

    result = _invoke(cli, "--environment", "bogus")

    assert result.exit_code == 2
    assert "is not one of" in result.output
    assert "'user_facing'" in result.output
    assert calls == []


def test_literal_default_is_shown_and_delivered(tmp_path):
    _, cli, calls = _application(tmp_path, Literal["hybrid", "semantic", "fts"], default="hybrid")

    help_result = _invoke(cli, "--help")
    result = _invoke(cli)

    assert help_result.exit_code == 0, help_result.output
    assert "<hybrid|semantic|fts>" in help_result.output
    assert "default: hybrid" in help_result.output
    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == ["hybrid"]
    assert type(calls[0]) is str


def test_integer_literal_option_delivers_integers(tmp_path):
    _, cli, calls = _application(tmp_path, Literal[1, 2, 3])

    help_result = _invoke(cli, "--help")
    result = _invoke(cli, "--environment", "2")
    rejected = _invoke(cli, "--environment", "4")

    assert "<1|2|3>" in help_result.output
    assert result.exit_code == 0, (result.output, result.exception)
    assert rejected.exit_code == 2
    assert calls == [2]
    assert type(calls[0]) is int


@pytest.mark.parametrize(
    ("annotation", "default"),
    [
        (list[Lane], ...),
        (list[Lane] | None, None),
        (Optional[list[Lane]], None),
    ],
)
def test_literal_lists_are_repeated_native_options(tmp_path, annotation, default):
    _, cli, calls = _application(tmp_path, annotation, default=default)

    help_result = _invoke(cli, "--help")
    result = _invoke(cli, "--environment", "developer_facing", "--environment", "internal")
    rejected = _invoke(cli, "--environment", "bogus")

    assert help_result.exit_code == 0, help_result.output
    assert "<list[user_facing|developer_facing|internal]>" in help_result.output
    assert result.exit_code == 0, (result.output, result.exception)
    assert rejected.exit_code == 2
    assert "is not one of" in rejected.output
    assert calls == [["developer_facing", "internal"]]
    assert all(type(value) is str for value in calls[0])


@pytest.mark.parametrize("annotation", [list[Lane] | None, Optional[list[Lane]]])
def test_omitted_optional_literal_list_delivers_the_default(tmp_path, annotation):
    _, cli, calls = _application(tmp_path, annotation, default=None)

    result = _invoke(cli)

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [None]


def test_mixed_literal_keeps_the_text_fallback(tmp_path):
    _, cli, calls = _application(tmp_path, Literal["auto", 1])

    result = _invoke(cli, "--environment", "auto")

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == ["auto"]


def test_endpoint_enums_keep_their_members(tmp_path):
    _, cli, calls = _application(tmp_path, list[_Color])

    result = _invoke(cli, "--environment", "red", "--environment", "blue")

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [[_Color.RED, _Color.BLUE]]
    assert all(isinstance(value, _Color) for value in calls[0])


@pytest.mark.parametrize(
    ("annotation", "example"),
    [
        (dict[str, str], '{"key": "value"}'),
        (list[dict[str, int]], '["value"]'),
    ],
)
def test_structured_options_document_their_json_form(tmp_path, annotation, example):
    _, cli, calls = _application(tmp_path, annotation)

    help_result = _invoke(cli, "--help")
    result = _invoke(cli, "--environment", "not-json")

    assert help_result.exit_code == 0, help_result.output
    assert "JSON" in help_result.output
    assert isinstance(result.exception, CliInvocationError), result.exception
    assert result.exception.code == "invalid_cli_json"
    assert example in str(result.exception)
    assert calls == []


def test_structured_options_still_accept_json(tmp_path):
    _, cli, calls = _application(tmp_path, dict[str, list[Lane]])
    value = {"lanes": ["internal"]}

    result = _invoke(cli, "--environment", json.dumps(value))

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [value]


@pytest.mark.parametrize(
    ("annotation", "raw", "expected"),
    [
        (int | Literal["all"], "all", "all"),
        (int | Literal["all"], "3", 3),
        (Literal["a"] | Literal["b"] | int, "b", "b"),
    ],
)
def test_literal_unions_with_other_types_keep_the_text_fallback(
    tmp_path, annotation, raw, expected
):
    _, cli, calls = _application(tmp_path, annotation)

    help_result = _invoke(cli, "--help")
    result = _invoke(cli, "--environment", raw)

    assert help_result.exit_code == 0, (help_result.output, help_result.exception)
    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [expected]


@pytest.mark.parametrize(
    ("annotation", "value"),
    [
        (list[Literal["a", "b"] | None], ["a", None]),
        (list[list[Literal["a", "b"]]], [["a"], ["b"]]),
        (list[tuple[Literal["a", "b"], int]], [["a", 1]]),
    ],
)
def test_nested_literal_lists_accept_json(tmp_path, annotation, value):
    _, cli, calls = _application(tmp_path, annotation)

    help_result = _invoke(cli, "--help")
    result = _invoke(cli, "--environment", json.dumps(value))

    assert help_result.exit_code == 0, (help_result.output, help_result.exception)
    assert result.exit_code == 0, (result.output, result.exception)
    assert len(calls) == 1
    assert json.loads(json.dumps(calls[0])) == value


def test_literal_tuple_items_deliver_raw_values(tmp_path):
    _, cli, calls = _application(tmp_path, tuple[Literal["a", "b"], int])

    result = _invoke(cli, "--environment", "b", "2")

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [("b", 2)]
    assert type(calls[0][0]) is str


def test_literal_choices_do_not_mix_equal_values_of_other_types():
    from stackemic.adapters.cli.runtime.typer_app import _typer_annotation

    integers = _typer_annotation(Literal[0, 1])
    booleans = _typer_annotation(Literal[False, True])
    floats = _typer_annotation(Literal[0.0, 1.0])

    assert integers is not str
    assert [member.value for member in integers] == [0, 1]
    assert booleans is str
    assert floats is str
    assert _typer_annotation(Literal[0, 1]) is integers


@pytest.mark.parametrize("value", ["_x_", "mro", "__x__", "_generate_next_value_"])
def test_literal_choices_accept_reserved_enum_names(tmp_path, value):
    _, cli, calls = _application(tmp_path, Literal[value, "other"])

    result = _invoke(cli, "--environment", value)

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [value]
