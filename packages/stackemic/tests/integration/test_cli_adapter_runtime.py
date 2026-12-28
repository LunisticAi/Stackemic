"""End-to-end integration tests for generated CLI runtime.

Proves a Stackemic app exposes selected endpoints through app.cli and the
stackemic cli launcher without starting an HTTP service.
"""

from __future__ import annotations

import logging
import sys
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import anyio
import pytest
from pydantic import BaseModel as PydanticModel
from stackemic import GET, POST, BaseModel, Model, Stack, Stackemic
from stackemic.access import Access
from stackemic.adapters.sdk import ApplicationInvocationContext
from stackemic.core.errors import PermissionDeniedError
from stackemic.tooling.commands.cli import handle_cli
from stackemic.tooling.testing.helpers import testing_database_for

from ._entrypoints import bind_cli


class _LaneSpec(PydanticModel):
    subjects: list[str]


class _SearchSpec(PydanticModel):
    lanes: _LaneSpec
    limit: int


@pytest.mark.integration
def test_cli_facade_is_attached() -> None:
    """Stackemic with TyperAdapter and bound application exposes app.cli."""
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_cli_facade_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

    runtime = Stackemic(
        "int-cli-facade",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("User.*",), access=False)

    assert hasattr(runtime, "cli")
    assert runtime.cli is runtime.outputs["cli"].target
    assert runtime.cli.__stackemic_facade_name__ == "cli"


@pytest.mark.integration
def test_cli_module_exposes_only_explicit_endpoint_without_plugin() -> None:
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_declared_cli_users"

        @GET("", auth=False)
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

        @GET("hidden")
        def hidden(self) -> list[dict[str, str]]:
            return []

    runtime = Stackemic(
        "int-declared-cli",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
    )
    runtime.typer.application(
        "app",
        endpoints={
            "User.list": {"command": "users list", "output": "json"},
        },
    )

    assert runtime.cli.main(["users", "list"], application="app") == 0
    assert tuple(mapping.command for mapping in runtime.cli.application_mappings["app"]) == (
        ("users", "list"),
    )


@pytest.mark.integration
def test_cli_main_list_returns_zero() -> None:
    """app.cli.main for a GET list command returns exit code 0."""
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_cli_list_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

    runtime = Stackemic(
        "int-cli-list",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("User.*",), access=False)

    exit_code = runtime.cli.main(["user", "list", "--output", "json"])
    assert exit_code == 0


@pytest.mark.integration
def test_cli_workspace_reaches_request_scoped_endpoint_context(
    tmp_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Workspace(Stack(BaseModel)):
        @GET("")
        def show(self) -> str:
            return f"{self.ctx.transport}:{self.ctx.workspace_path}"

    runtime = Stackemic(
        "int-cli-workspace",
        stacks=[Workspace],
        database=testing_database_for([Workspace]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Workspace.*",), access=False)
    workspace = tmp_path / "repository"
    workspace.mkdir()

    exit_code = runtime.cli.main(
        ["workspace", "show"],
        workspace=workspace,
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "cli:" in output
    assert str(workspace.resolve()) in output


@pytest.mark.integration
def test_cli_main_create_returns_zero() -> None:
    """app.cli.main for a POST create command with params returns exit code 0."""
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_cli_create_users"

        @POST("")
        def create(self, name: str) -> dict[str, str]:
            return {"name": name}

    runtime = Stackemic(
        "int-cli-create",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("User.*",), access=False)

    exit_code = runtime.cli.main(["user", "create", "--name", "Ada"])
    assert exit_code == 0


@pytest.mark.integration
def test_cli_scheduler_policy_uses_declared_route_mutability() -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Record(Stack(Model)):
        __tablename__ = "int_cli_scheduler_policy"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

        @POST("")
        def create(self, value: str) -> dict[str, str]:
            return {"value": value}

    runtime = Stackemic(
        "int-cli-scheduler-policy",
        stacks=[Record],
        database=testing_database_for([Record]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Record.*",), access=False)

    assert runtime.cli.is_read_only(["record", "list", "--output", "json"])
    assert not runtime.cli.is_read_only(["record", "create", "--value", "one"])


@pytest.mark.integration
def test_cli_main_enforces_route_timeout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Budget(Stack(BaseModel)):
        __tablename__ = "int_cli_route_timeout"

        @POST("run", resilience={"timeout_seconds": 0.01})
        async def run(self) -> str:
            await anyio.sleep(0.05)
            return "completed"

    runtime = Stackemic(
        "int-cli-route-timeout",
        stacks=[Budget],
        database=testing_database_for([Budget]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Budget.*",), access=False)

    exit_code = runtime.cli.main(["budget", "run"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert '"code": "request_timeout"' in output


@pytest.mark.integration
def test_cli_main_invokes_endpoint_with_structured_request_model(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Memory(Stack(BaseModel)):
        @POST("search")
        def search(self, spec: _SearchSpec) -> dict[str, object]:
            return spec.model_dump()

    runtime = Stackemic(
        "int-cli-structured-request",
        stacks=[Memory],
        database=testing_database_for([Memory]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Memory.*",), access=False)

    exit_code = runtime.cli.main(
        [
            "memory",
            "search",
            "--spec",
            '{"lanes":{"subjects":["Alice"]},"limit":1}',
        ]
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert '"subjects": [' in output
    assert '"Alice"' in output
    assert '"limit": 1' in output


@pytest.mark.integration
def test_cli_main_reports_malformed_structured_json(capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Memory(Stack(BaseModel)):
        @POST("search")
        def search(self, spec: _SearchSpec) -> dict[str, object]:
            return spec.model_dump()

    runtime = Stackemic(
        "int-cli-malformed-structured-request",
        stacks=[Memory],
        database=testing_database_for([Memory]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Memory.*",), access=False)

    exit_code = runtime.cli.main(["memory", "search", "--spec", '{"lanes":'])

    output = capsys.readouterr().out
    assert exit_code == 2
    assert "Invalid JSON for CLI option 'spec'" in output
    assert '"field": "spec"' in output


@pytest.mark.integration
def test_cli_main_reports_runtime_contract_validation_details(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Memory(Stack(BaseModel)):
        @POST("search")
        def search(self, spec: _SearchSpec) -> dict[str, object]:
            return spec.model_dump()

    runtime = Stackemic(
        "int-cli-invalid-structured-request",
        stacks=[Memory],
        database=testing_database_for([Memory]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Memory.*",), access=False)

    exit_code = runtime.cli.main(["memory", "search", "--spec", '{"lanes":{"subjects":[]}}'])

    output = capsys.readouterr().out
    assert exit_code == 2
    assert '"code": "request_validation_failed"' in output
    assert '"field": "spec.limit"' in output
    assert '"code": "missing"' in output
    assert '"input"' not in output


@pytest.mark.integration
def test_route_not_included_absent_from_names() -> None:
    """Routes not matched by bound application membership are absent from names()."""
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_cli_exclude_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

        @POST("")
        def create(self, name: str) -> dict[str, str]:
            return {"name": name}

    runtime = Stackemic(
        "int-cli-exclude",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("User.list",), access=False)

    names = runtime.cli.to_dict().get("names", [])
    assert " ".join(["user", "list"]) in names
    assert " ".join(["user", "create"]) not in names


@pytest.mark.integration
def test_cli_main_help_does_not_invoke_executor() -> None:
    """--help returns 0 and displays help without executing the route."""
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_cli_help_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

    runtime = Stackemic(
        "int-cli-help",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("User.*",), access=False)

    exit_code = runtime.cli.main(["user", "list", "--help"])
    assert exit_code == 0


@pytest.mark.integration
def test_server_error_result_returns_exit_code_one() -> None:
    """An endpoint that fails with a server error makes app.cli.main return exit code 1."""
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class User(Stack(Model)):
        __tablename__ = "int_cli_error_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

        @GET("fail")
        def fail(self) -> None:
            raise RuntimeError("intentional test failure")

    runtime = Stackemic(
        "int-cli-error",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("User.*",), access=False)

    exit_code = runtime.cli.main(["user", "fail"])
    assert exit_code == 1


@pytest.mark.integration
def test_cli_commands_launcher_delegates_to_persistent_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        cli_commands=lambda: {"names": [["user", "list"]]},
    )
    monkeypatch.setattr(
        "stackemic.tooling.commands.cli.ApplicationRuntimeClient",
        lambda **kwargs: runtime,
    )
    assert handle_cli(Namespace(cli_cmd="commands", app_ref="shop", json=True)) == 0


@pytest.mark.integration
def test_cli_run_launcher_delegates_to_persistent_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    runtime = SimpleNamespace(
        ensure_running=lambda: None,
        invoke_cli=lambda argv: (
            calls.append(argv) or SimpleNamespace(exit_code=0, stdout="", stderr="")
        ),
    )
    monkeypatch.setattr(
        "stackemic.tooling.commands.cli.ApplicationRuntimeClient",
        lambda **kwargs: runtime,
    )
    args = Namespace(
        cli_cmd="run",
        app_ref="shop",
        command_args=("user", "list", "--output", "json"),
    )
    assert handle_cli(args) == 0
    assert calls == [["user", "list", "--output", "json"]]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("auth_mode", "credential", "expected_exit", "expected_calls"),
    [
        ("public", None, 0, 1),
        ("inherit", None, 1, 0),
        ("required", None, 1, 0),
        ("inherit", "malformed", 1, 0),
        ("inherit", "invalid", 1, 0),
        ("inherit", "expired", 1, 0),
        ("inherit", "valid", 0, 1),
        ("required", "valid", 0, 1),
    ],
)
def test_cli_auth_modes_and_application_credentials(
    auth_mode: str,
    credential: str | None,
    expected_exit: int,
    expected_calls: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    calls: list[str] = []

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> dict[str, bool]:
            calls.append("health")
            return {"ok": True}

    def require_bearer(_route, request, _config) -> None:
        supplied = request.headers.get("Authorization")
        if supplied != "Bearer valid":
            raise PermissionDeniedError(f"application credential rejected: {supplied}")
        request.state.user = SimpleNamespace(id="service")

    runtime = Stackemic(
        f"int-cli-auth-{auth_mode}-{credential}",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=require_bearer,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access=auth_mode)
    context = ApplicationInvocationContext(
        headers=({"Authorization": f"Bearer {credential}"} if credential is not None else {})
    )

    exit_code = runtime.cli.main(
        ["status", "health"],
        invocation_context=context,
    )

    assert exit_code == expected_exit
    assert len(calls) == expected_calls
    output = capsys.readouterr()
    assert "Bearer" not in output.out
    assert "Bearer" not in output.err
    if credential is not None:
        assert credential not in output.out
        assert credential not in output.err


@pytest.mark.integration
def test_direct_cli_redacts_policy_handler_and_log_output(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> str:
            print("handler saw direct-output-secret")
            return "ok"

    def resolve_identity(_route, request, _config) -> None:
        print(f"policy saw {request.headers['Authorization']}")
        logging.getLogger(__name__).error(
            "auth header was %s",
            request.headers["Authorization"],
        )
        request.state.user = SimpleNamespace(id="service")

    runtime = Stackemic(
        "int-cli-output-redaction",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=resolve_identity,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access="required")

    with caplog.at_level("ERROR"):
        exit_code = runtime.cli.main(
            ["status", "health"],
            invocation_context=ApplicationInvocationContext(
                headers={"Authorization": "Bearer direct-output-secret"}
            ),
        )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "direct-output-secret" not in captured.out
    assert "direct-output-secret" not in captured.err
    assert "direct-output-secret" not in caplog.text
    assert "[REDACTED]" in f"{captured.out}{captured.err}{caplog.text}"


@pytest.mark.integration
def test_short_application_secret_does_not_corrupt_public_cli_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> str:
            return "DATA"

    runtime = Stackemic(
        "int-cli-short-secret-redaction",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access="public")

    assert (
        runtime.cli.main(
            ["status", "health"],
            invocation_context=ApplicationInvocationContext(headers={"X-API-Key": "A"}),
        )
        == 0
    )
    assert "DATA" in capsys.readouterr().out


@pytest.mark.integration
def test_cli_identity_is_fresh_for_each_sequential_invocation() -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    observed: list[tuple[str | None, object | None]] = []

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> dict[str, bool]:
            return {"ok": True}

    def resolve_identity(_route, request, _config) -> None:
        token = request.headers.get("Authorization")
        previous = request.state.user
        user_id = token.removeprefix("Bearer ") if token else None
        request.state.user = SimpleNamespace(id=user_id) if user_id else None
        observed.append((user_id, previous))
        if user_id is None:
            raise PermissionDeniedError("missing identity")

    runtime = Stackemic(
        "int-cli-auth-isolation",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=resolve_identity,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access="required")

    assert (
        runtime.cli.main(
            ["status", "health"],
            invocation_context=ApplicationInvocationContext(headers={"Authorization": "Bearer A"}),
        )
        == 0
    )
    assert (
        runtime.cli.main(
            ["status", "health"],
            invocation_context=ApplicationInvocationContext(headers={"Authorization": "Bearer B"}),
        )
        == 0
    )
    assert runtime.cli.main(["status", "health"]) == 1

    assert observed == [("A", None), ("B", None), (None, None)]


@pytest.mark.integration
def test_concurrent_cli_invocations_isolate_principals_and_request_ids() -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    rendezvous = Barrier(2)
    observation_lock = Lock()
    observed: list[tuple[str, str | None]] = []

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> dict[str, str | None]:
            request_id = self.request.request_id
            with observation_lock:
                observed.append((self.current_user.id, request_id))
            return {
                "principal": self.current_user.id,
                "request_id": request_id,
            }

    def resolve_identity(_route, request, _config) -> None:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        request.state.user = SimpleNamespace(id=token)
        rendezvous.wait(timeout=5)

    runtime = Stackemic(
        "int-cli-concurrent-auth-isolation",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=resolve_identity,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access="required")

    def invoke(identity: str) -> int:
        return runtime.cli.main(
            ["status", "health"],
            invocation_context=ApplicationInvocationContext(
                headers={"Authorization": f"Bearer {identity}"},
                request_id=f"request-{identity}",
            ),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        exits = list(pool.map(invoke, ("A", "B")))

    assert exits == [0, 0]
    assert sorted(observed) == [
        ("A", "request-A"),
        ("B", "request-B"),
    ]


@pytest.mark.integration
def test_concurrent_cli_output_redaction_is_request_local_and_restores_streams(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    first_entered = Event()
    second_entered = Event()
    release_second = Event()

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> str:
            print(f"HANDLER-CREDENTIAL={self.current_user.id}")
            return self.current_user.id

    def resolve_identity(_route, request, _config) -> None:
        identity = request.headers["Authorization"].removeprefix("Bearer ")
        request.state.user = SimpleNamespace(id=identity)
        if identity == "alpha-secret":
            first_entered.set()
            assert second_entered.wait(timeout=5)
        else:
            assert first_entered.wait(timeout=5)
            second_entered.set()
            assert release_second.wait(timeout=5)
        print(f"POLICY-CREDENTIAL={identity}")

    runtime = Stackemic(
        "int-cli-concurrent-output-redaction",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=resolve_identity,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access="required")

    def invoke(identity: str) -> int:
        try:
            return runtime.cli.main(
                ["status", "health"],
                invocation_context=ApplicationInvocationContext(
                    headers={"Authorization": f"Bearer {identity}"},
                    request_id=f"request-{identity}",
                ),
            )
        finally:
            if identity == "alpha-secret":
                release_second.set()

    original_stdout = sys.stdout
    original_stderr = sys.stderr
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            exits = list(pool.map(invoke, ("alpha-secret", "beta-secret")))
        stdout_restored = sys.stdout is original_stdout
        stderr_restored = sys.stderr is original_stderr
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr

    captured = capsys.readouterr()
    rendered = f"{captured.out}{captured.err}"
    assert exits == [0, 0]
    assert stdout_restored is True
    assert stderr_restored is True
    assert "alpha-secret" not in rendered
    assert "beta-secret" not in rendered
    assert rendered.count("[REDACTED]") >= 4


@pytest.mark.integration
def test_arbitrary_application_identity_header_is_redacted_by_direct_cli(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    class Status(Stack(BaseModel)):
        @GET("")
        def health(self) -> str:
            sys.stdout.writelines(("HANDLER-IDENTITY=", self.current_user.id, "\n"))
            sys.stderr.writelines(("HANDLER-STDERR=", self.current_user.id, "\n"))
            sys.stdout.buffer.write(f"HANDLER-BYTES={self.current_user.id}\n".encode())
            sys.stderr.buffer.writelines(
                (b"HANDLER-STDERR-BYTES=", self.current_user.id.encode(), b"\n")
            )
            identity_prefix, identity_suffix = self.current_user.id.rsplit("-", 1)
            sys.stdout.write(f"HANDLER-SPLIT={identity_prefix}-")
            sys.stdout.write(f"{identity_suffix}\n")
            sys.stderr.buffer.write(f"HANDLER-STDERR-SPLIT={identity_prefix}-".encode())
            sys.stderr.buffer.write(f"{identity_suffix}\n".encode())
            return self.current_user.id

    def resolve_identity(_route, request, _config) -> None:
        identity = request.headers["X-Identity"]
        sys.stdout.writelines(("POLICY-IDENTITY=", identity, "\n"))
        sys.stderr.buffer.write(f"POLICY-STDERR-BYTES={identity}\n".encode())
        request.state.user = SimpleNamespace(id=identity)

    runtime = Stackemic(
        "int-cli-arbitrary-header-redaction",
        stacks=[Status],
        database=testing_database_for([Status]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=resolve_identity,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Status.*",), access="required")

    assert (
        runtime.cli.main(
            ["status", "health"],
            invocation_context=ApplicationInvocationContext(
                headers={"X-Identity": "opaque-identity-secret"}
            ),
        )
        == 0
    )
    rendered = capsys.readouterr()
    output = f"{rendered.out}{rendered.err}"
    assert "opaque-identity-secret" not in output
    assert output.count("[REDACTED]") >= 9


@pytest.mark.integration
def test_cli_permission_policies_use_resolved_application_principal() -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    calls: list[str] = []

    class Admin(Stack(BaseModel)):
        @GET(
            "",
            permissions=["admin", "records:read"],
            auth={"require_all_permissions": True},
        )
        def inspect(self) -> str:
            calls.append(self.current_user.id)
            return self.current_user.id

    principals = {
        "allowed": SimpleNamespace(
            id="allowed",
            granted=["admin", "records:read"],
        ),
        "wrong-role": SimpleNamespace(
            id="wrong-role",
            granted=["records:read"],
        ),
        "wrong-permission": SimpleNamespace(
            id="wrong-permission",
            granted=["admin", "records:write"],
        ),
    }

    def resolve_identity(_route, request, _config) -> None:
        identity = request.headers["Authorization"].removeprefix("Bearer ")
        request.state.user = principals[identity]

    runtime = Stackemic(
        "int-cli-role-permission",
        stacks=[Admin],
        access=Access(permissions=("records:read", "records:write")),
        database=testing_database_for([Admin]),
        adapters=[TyperAdapter()],
        plugins=[],
        auth_policy=resolve_identity,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    bind_cli(runtime, include=("Admin.*",), access="required")

    def invoke(identity: str) -> int:
        return runtime.cli.main(
            ["admin", "inspect"],
            invocation_context=ApplicationInvocationContext(
                headers={"Authorization": f"Bearer {identity}"}
            ),
        )

    assert invoke("wrong-role") == 1
    assert invoke("wrong-permission") == 1
    assert invoke("allowed") == 0
    assert calls == ["allowed"]
