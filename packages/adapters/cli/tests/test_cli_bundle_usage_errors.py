from typing import Literal

import pytest
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.databases import SQLite
from stackemic.runtime.application_service.cli_workers import CliRequest, run_cli_invocation

Mode = Literal["hybrid", "semantic", "fts"]


def _application(tmp_path):
    calls = []

    def search(self, query: str, mode: Mode = "hybrid"):
        calls.append((query, mode))
        return {"query": query, "mode": mode}

    class Search(Stack(BaseModel)):
        query = POST(auth=False)(search)

    api = Stackemic(
        "cli-usage-errors",
        stacks=[Search],
        database=SQLite(),
        adapters=[TyperAdapter()],
        project_root=tmp_path,
        mode="dev",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    api.typer.application(endpoints="Search.query", access="public")
    return api, calls


def _main(api, tmp_path, *args):
    return api.cli.main(["search", "query", *args], workspace=tmp_path)


def test_invalid_choice_returns_usage_exit_code_and_names_choices(tmp_path, capsys):
    api, calls = _application(tmp_path)

    exit_code = _main(api, tmp_path, "--query", "docs", "--mode", "bogus")

    stderr = capsys.readouterr().err
    assert exit_code == 2
    assert "'bogus' is not one of" in stderr
    assert "'hybrid'" in stderr
    assert "Usage:" in stderr
    assert calls == []


def test_unknown_option_returns_usage_exit_code(tmp_path, capsys):
    api, calls = _application(tmp_path)

    exit_code = _main(api, tmp_path, "--query", "docs", "--unknown", "x")

    assert exit_code == 2
    assert "--unknown" in capsys.readouterr().err
    assert calls == []


def test_missing_required_option_returns_usage_exit_code(tmp_path, capsys):
    api, calls = _application(tmp_path)

    exit_code = _main(api, tmp_path)

    assert exit_code == 2
    assert "--query" in capsys.readouterr().err
    assert calls == []


def test_help_still_returns_zero(tmp_path, capsys):
    api, calls = _application(tmp_path)

    exit_code = _main(api, tmp_path, "--help")

    assert exit_code == 0
    assert "<hybrid|semantic|fts>" in capsys.readouterr().out
    assert calls == []


def test_valid_choice_still_reaches_the_endpoint(tmp_path):
    api, calls = _application(tmp_path)

    exit_code = _main(api, tmp_path, "--query", "docs", "--mode", "fts")

    assert exit_code == 0
    assert calls == [("docs", "fts")]


def test_abort_returns_one(tmp_path, capsys):
    typer = pytest.importorskip("typer")
    from stackemic.adapters.cli.runtime.bundle import CliBundle

    app = typer.Typer()

    @app.command()
    def stop():
        raise typer.Abort()

    bundle = CliBundle(app_name="abort", typer_app_name="abort", typer_app=app)

    exit_code = bundle.main([], workspace=tmp_path)

    assert exit_code == 1
    assert "Aborted" in capsys.readouterr().err


def test_installed_invocation_matches_in_process_usage_error(tmp_path, capsys):
    api, calls = _application(tmp_path)
    argv = ("search", "query", "--query", "docs", "--mode", "bogus")

    direct_exit = api.cli.main(list(argv), workspace=tmp_path)
    direct_stderr = capsys.readouterr().err
    installed = run_cli_invocation(
        api,
        "cli-usage-errors",
        CliRequest(
            argv=argv,
            workspace=str(tmp_path),
            application_context={"headers": {}},
            environment={},
        ),
    )

    assert installed["exit_code"] == direct_exit == 2
    assert installed["stderr"] == direct_stderr
    assert not installed["stderr"].startswith("Error: ")
    assert calls == []


def test_usage_error_stays_plain_text_with_json_output(tmp_path, capsys):
    api, calls = _application(tmp_path)

    exit_code = _main(api, tmp_path, "--query", "docs", "--mode", "bogus", "--output", "json")

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert "'bogus' is not one of" in captured.err
    assert not captured.err.lstrip().startswith("{")
    assert calls == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [(400, 2), (422, 2), (401, 1), (403, 1), (404, 1), (409, 1), (500, 1), (504, 1), (None, 1)],
)
def test_a_failed_command_exits_with_2_for_invalid_input_and_1_otherwise(
    tmp_path, capsys, status, expected
):
    typer = pytest.importorskip("typer")
    from stackemic.adapters.cli.errors import CliInvocationError
    from stackemic.adapters.cli.runtime.bundle import CliBundle

    app = typer.Typer()

    @app.command()
    def run():
        if status is None:
            raise CliInvocationError("failed")
        raise CliInvocationError(
            "failed", status=status, code="some_code", details={"detail": {"code": "some_code"}}
        )

    bundle = CliBundle(app_name="status", typer_app_name="status", typer_app=app)

    exit_code = bundle.main([], workspace=tmp_path)

    assert exit_code == expected
    assert "failed" in capsys.readouterr().out
