"""Idempotent endpoints published as commands take a key or get one for each run."""

from __future__ import annotations

import re
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.cli.errors import CliInvocationError
from stackemic.adapters.cli.launcher import main
from stackemic.adapters.cli.projection.mapping import map_endpoint_definitions
from stackemic.adapters.cli.projection.options import CLI_EXTENSION_FIELDS
from stackemic.adapters.cli.runtime.typer_app import build_typer_app
from stackemic.adapters.sdk import ApplicationInvocationContext, resolve_endpoint_definitions
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.plugins.idempotency import Idempotency
from stackemic.runtime.application_service.client import (
    ApplicationRuntimeError,
    ApplicationRuntimeOverloaded,
    ApplicationRuntimeStopping,
)
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for
from typer.testing import CliRunner


def _cli(stack: type, endpoints: Any) -> tuple[Stackemic, Any]:
    app = Stackemic(
        "cli-idempotency",
        stacks=[stack],
        database=testing_database_for([stack]),
        plugins=[Idempotency()],
        adapters=[StarletteAdapter(), TyperAdapter()],
        mode="dev",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    ctx = SimpleNamespace(
        routes=tuple(app.config.iter_routes()),
        config=app.config,
        executor=app._executor,
        bindings=SimpleNamespace(owner_app=app),
    )
    resolved = resolve_endpoint_definitions(
        ctx, endpoints, interface="cli", surface_name="cli", extension_fields=CLI_EXTENSION_FIELDS
    )
    return app, build_typer_app(
        map_endpoint_definitions(resolved, surface_name="cli"),
        ctx,
        typer_app_name="cli",
        native_options={"managed_output": True},
    )


@pytest.fixture
def cli() -> Iterator[Any]:
    class Counter(Stack(BaseModel)):
        __tablename__ = "cli_idempotency_counters"
        label: str

        @POST("bump", idempotency={"scope": "application"})
        def bump(self, label: str = "a") -> dict[str, Any]:
            Session.add(Counter(label=label))
            Session.flush()
            return {
                "count": Session.query(Counter).count(),
                "key": self.request.headers.get("idempotency-key"),
            }

        @GET("plain")
        def plain(self) -> dict[str, int]:
            return {"count": Session.query(Counter).count()}

    app, commands = _cli(
        Counter, {"Counter.bump": {"name": "bump"}, "Counter.plain": {"name": "plain"}}
    )
    with LifespanTestClient(app.app):
        yield commands


def test_the_same_key_applies_one_change(cli) -> None:
    runner = CliRunner()
    first = runner.invoke(cli, ["bump", "--idempotency-key", "k1"])
    replay = runner.invoke(cli, ["bump", "--idempotency-key", "k1"])
    conflict = runner.invoke(cli, ["bump", "--idempotency-key", "k1", "--label", "b"])
    plain = runner.invoke(cli, ["plain"])

    assert first.exit_code == 0, first.exception
    assert first.output == replay.output
    assert '"key": "k1"' in first.output
    assert isinstance(conflict.exception, CliInvocationError)
    assert conflict.exception.code == "idempotency_key_conflict"
    assert '"count": 1' in plain.output


def test_each_run_without_a_key_is_a_new_change(cli) -> None:
    runner = CliRunner()
    outputs = [runner.invoke(cli, ["bump"]).output for _ in range(2)]
    keys = [re.search(r'"key": "([0-9a-f-]{36})"', output) for output in outputs]
    assert all(keys), outputs
    assert keys[0][1] != keys[1][1]
    assert '"count": 2' in outputs[1]


def test_the_invocation_context_supplies_the_default_key(cli) -> None:
    runner = CliRunner()
    context = ApplicationInvocationContext(headers={"Idempotency-Key": "from-launcher"})
    default = runner.invoke(cli, ["bump"], obj=context)
    explicit = runner.invoke(cli, ["bump", "--idempotency-key", "k1"], obj=context)
    assert '"key": "from-launcher"' in default.output
    assert '"key": "k1"' in explicit.output


@pytest.mark.parametrize(
    ("key", "code"),
    [
        ("", "idempotency_key_required"),
        ("k" * 256, "idempotency_key_too_long"),
        ("line\nbreak", "invalid_cli_arguments"),
    ],
)
def test_invalid_keys_are_refused(cli, key: str, code: str) -> None:
    result = CliRunner().invoke(cli, ["bump", "--idempotency-key", key])
    assert isinstance(result.exception, CliInvocationError)
    assert result.exception.code == code


def test_only_idempotent_commands_have_the_option(cli) -> None:
    runner = CliRunner()
    options = {"env": {"COLUMNS": "200", "NO_COLOR": "1"}}
    assert "--idempotency-key" in runner.invoke(cli, ["bump", "--help"], **options).output
    assert "--idempotency-key" not in runner.invoke(cli, ["plain", "--help"], **options).output


def test_an_endpoint_argument_with_the_same_name_must_be_renamed() -> None:
    class Import(Stack(BaseModel)):
        __tablename__ = "cli_idempotency_collision"

        @POST("run", idempotency={"scope": "application"})
        def run(self, idempotency_key: str) -> dict[str, str]:
            return {"value": idempotency_key}

    with pytest.raises(ValueError, match="'idempotency_key' is reserved"):
        _cli(Import, ["Import.run"])
    _cli(Import, {"Import.run": {"arguments": {"idempotency_key": {"name": "import_key"}}}})


def _launch(error: Exception, argv: list[str]) -> str:
    sent: list[ApplicationInvocationContext] = []

    def invoke_cli(_argv, *, invocation_context):
        sent.append(invocation_context)
        raise error

    runtime = SimpleNamespace(ensure_running=lambda: None, invoke_cli=invoke_cli)
    with patch("stackemic.adapters.cli.launcher.ApplicationRuntimeClient", return_value=runtime):
        assert main(app_name="myapp", argv=argv) == 1
    return sent[0].headers["idempotency-key"]


@pytest.mark.parametrize("error_type", [ApplicationRuntimeError, ApplicationRuntimeStopping])
def test_the_launcher_prints_the_key_of_a_run_with_an_unknown_result(error_type, capsys) -> None:
    key = _launch(error_type("connection closed"), ["bump"])
    error = capsys.readouterr().err
    assert "Error: connection closed" in error
    assert f"--idempotency-key {key}" in error


def test_the_launcher_prints_no_key_when_it_cannot_help(capsys) -> None:
    _launch(ApplicationRuntimeOverloaded("full", queue_depth=1, retry_after_seconds=1), ["bump"])
    _launch(ApplicationRuntimeError("closed"), ["bump", "--idempotency-key", "mine"])
    _launch(ApplicationRuntimeError("closed"), ["bump", "--idempotency-key=mine"])
    assert "--idempotency-key" not in capsys.readouterr().err
