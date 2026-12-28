import json
from collections.abc import Mapping
from datetime import date
from typing import Annotated, Dict, Optional

import pytest
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.errors import CliInvocationError
from stackemic.databases import SQLite
from typer.main import get_command
from typer.testing import CliRunner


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
        "cli-structured-arguments",
        stacks=[Task],
        database=SQLite(),
        adapters=[TyperAdapter()],
        project_root=tmp_path,
        mode="dev",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    cli = api.typer.application(endpoints="Task.launch", access="public")
    return api, cli, calls


@pytest.mark.parametrize(
    ("annotation", "value"),
    [
        (dict[str, str], {"MODE": "test"}),
        (Dict[str, str], {"MODE": "test"}),
        (dict, {"MODE": "test"}),
        (dict[str, int], {"workers": 2}),
        (Mapping[str, int], {"workers": 2}),
        (Mapping[int, int], {1: 2}),
        (Annotated[dict[str, str], "environment"], {"MODE": "test"}),
        (dict[str, list[int]], {"ports": [8000, 8001]}),
        (list[dict[str, int]], [{"workers": 2}]),
    ],
)
def test_dictionary_arguments_build_help_and_deliver_typed_values(tmp_path, annotation, value):
    api, cli, calls = _application(tmp_path, annotation)

    assert get_command(cli) is not None
    help_result = CliRunner().invoke(cli, ["task", "launch", "--help"])
    assert help_result.exit_code == 0, help_result.output
    assert "--environment" in help_result.output
    assert calls == []

    result = CliRunner().invoke(cli, ["task", "launch", "--environment", json.dumps(value)])

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [value]


@pytest.mark.parametrize("annotation", [dict[str, str] | None, Optional[dict[str, str]]])
@pytest.mark.parametrize("raw", [None, "null", "{}", '{"MODE":"test"}'])
def test_optional_dictionary_accepts_omission_null_and_json(tmp_path, annotation, raw):
    api, cli, calls = _application(tmp_path, annotation, default=None)
    args = ["task", "launch"]
    if raw is not None:
        args += ["--environment", raw]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [None if raw is None else json.loads(raw)]


@pytest.mark.parametrize(
    ("annotation", "default"),
    [
        (dict[str, str], {"MODE": "test"}),
        (dict[str, str], {}),
        (dict[str, date], {"start": date(2026, 10, 2)}),
        (list[dict[str, int]], [{"workers": 2}]),
    ],
)
def test_dictionary_default_is_preserved_when_option_is_omitted(tmp_path, annotation, default):
    api, cli, calls = _application(tmp_path, annotation, default=default)

    result = CliRunner().invoke(cli, ["task", "launch"])

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [default]


@pytest.mark.parametrize("raw", ["saved-environment", '{"MODE":"test"}'])
def test_dictionary_union_keeps_scalar_and_structured_branches(tmp_path, raw):
    api, cli, calls = _application(tmp_path, dict[str, str] | str)

    result = CliRunner().invoke(cli, ["task", "launch", "--environment", raw])

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [json.loads(raw) if raw.startswith("{") else raw]


@pytest.mark.parametrize("raw", [None, "null", "[]", '{"MODE":2}', '{"MODE":'])
def test_invalid_dictionary_never_calls_endpoint(tmp_path, raw):
    api, cli, calls = _application(tmp_path, dict[str, str])
    args = ["task", "launch"]
    if raw is not None:
        args += ["--environment", raw]

    result = CliRunner().invoke(cli, args)

    assert result.exit_code != 0
    assert calls == []
    if raw is not None:
        assert isinstance(result.exception, CliInvocationError), result.exception
        assert result.exception.status == 422
    if raw == '{"MODE":':
        assert result.exception.code == "invalid_cli_json"


def test_scalar_lists_keep_repeated_native_options(tmp_path):
    api, cli, calls = _application(tmp_path, list[int])

    result = CliRunner().invoke(cli, ["task", "launch", "--environment", "1", "--environment", "2"])

    assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [[1, 2]]
