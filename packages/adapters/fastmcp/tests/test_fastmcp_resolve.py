from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from stackemic.adapters.fastmcp import resolve
from stackemic.adapters.sdk import ApplicationInvocationContext
from stackemic.runtime.application_service.client import MCPRuntimeTarget
from stackemic.transport.headers import CaseInsensitiveHeaders

_RUNTIME_A = "00000000-0000-4000-8000-000000000001"
_CLIENT = "stackemic.adapters.fastmcp.resolve.ApplicationRuntimeClient"
_LOADER = "stackemic.adapters.fastmcp.resolve.load_application_invocation_context"
_APP_CONTEXT = ApplicationInvocationContext(
    headers={"Authorization": "Bearer application-secret"},
    provenance="installed-mcp",
)


def _target(
    name: str = "users",
    *,
    auth_contract: str = "application-context",
    headers: dict[str, str] | None = None,
) -> MCPRuntimeTarget:
    return MCPRuntimeTarget(
        name=name,
        url=f"http://127.0.0.1:1234/_stackemic/runtime/mcp/{name}",
        auth_contract=auth_contract,
        runtime_id=_RUNTIME_A,
        artifact_identity="artifact-a",
        request_timeout_seconds=30.0,
        headers=CaseInsensitiveHeaders(headers or {"X-Stackemic-Runtime-Token": "runtime-secret"}),
    )


def _runtime(targets: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(mcp_runtime_targets=lambda **_kwargs: targets)


def _run(capsys, argv: list[str], runtime: object, context=_APP_CONTEXT):
    with patch(_CLIENT, return_value=runtime) as client_cls, patch(_LOADER, return_value=context):
        code = resolve.main(argv)
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    return code, json.loads(lines[-1]), client_cls, captured


def test_resolve_prints_target_and_context_for_selected_server(capsys) -> None:
    code, payload, client_cls, captured = _run(
        capsys, ["--app", "myapp", "--server", "users"], _runtime({"users": _target()})
    )

    assert code == 0
    assert client_cls.call_args.kwargs["app_name"] == "myapp"
    assert payload["version"] == 1
    assert payload["server"] == "users"
    assert payload["auth_contract"] == "application-context"
    assert payload["target"]["url"] == "http://127.0.0.1:1234/_stackemic/runtime/mcp/users"
    assert payload["target"]["runtime_id"] == _RUNTIME_A
    assert payload["target"]["artifact_identity"] == "artifact-a"
    assert payload["target"]["request_timeout_seconds"] == 30.0
    assert payload["target"]["headers"]["x-stackemic-runtime-token"] == "runtime-secret"
    assert payload["context"]["headers"] == {"authorization": "Bearer application-secret"}
    assert captured.err == ""


def test_resolve_uses_only_server_when_unambiguous(capsys) -> None:
    code, payload, _, _ = _run(
        capsys,
        ["--app", "myapp"],
        _runtime({"default": _target("default", auth_contract="public")}),
    )
    assert code == 0
    assert payload["server"] == "default"
    assert payload["auth_contract"] == "public"


def test_resolve_requires_server_when_runtime_exposes_multiple(capsys) -> None:
    code, payload, _, _ = _run(
        capsys,
        ["--app", "myapp"],
        _runtime({"users": _target(), "admin": _target("admin")}),
    )
    assert code == 1
    assert payload["error"] == (
        "App 'myapp' exposes multiple MCP servers; select one with --server. "
        "Available: [admin, users]"
    )


def test_resolve_reports_unknown_server(capsys) -> None:
    code, payload, _, _ = _run(
        capsys, ["--app", "myapp", "--server", "nope"], _runtime({"users": _target()})
    )
    assert code == 1
    assert payload["error"] == (
        "MCP server 'nope' is not exposed by app 'myapp'. Available: [users]"
    )


def test_resolve_reports_missing_mcp_surface(capsys) -> None:
    code, payload, _, _ = _run(capsys, ["--app", "myapp"], _runtime({}))
    assert code == 1
    assert payload["error"] == "Installed app 'myapp' does not expose an MCP server."


def test_resolve_reports_runtime_failure(capsys) -> None:
    runtime = SimpleNamespace(
        mcp_runtime_targets=lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError("runtime unavailable")
        )
    )
    code, payload, _, _ = _run(capsys, ["--app", "myapp"], runtime)
    assert code == 1
    assert payload == {"version": 1, "error": "runtime unavailable"}


def test_resolve_fails_when_application_context_is_missing(capsys) -> None:
    code, payload, _, captured = _run(
        capsys,
        ["--app", "myapp"],
        _runtime({"default": _target("default")}),
        context=ApplicationInvocationContext(provenance="installed-mcp"),
    )
    assert code == 1
    assert payload["error"] == (
        "MCP server 'default' requires an application credential context "
        "before the installed proxy can start. Run stackemic mcp setup, or open its endpoints "
        'with api.fastmcp.server(access="public").'
    )
    assert "runtime-secret" not in captured.out + captured.err


@pytest.mark.parametrize(
    "headers",
    [{"User-Agent": "mcp-client"}, {"X-Stackemic-Default-Workspace-Path": "/home/user/shop"}],
)
def test_resolve_rejects_harmless_headers_as_application_credentials(capsys, headers) -> None:
    code, payload, _, _ = _run(
        capsys,
        ["--app", "myapp"],
        _runtime({"default": _target("default")}),
        context=ApplicationInvocationContext(headers=headers, provenance="installed-mcp"),
    )
    assert code == 1
    assert "application credential context" in payload["error"]


def test_resolve_accepts_arbitrary_application_owned_identity_header(capsys) -> None:
    code, payload, _, _ = _run(
        capsys,
        ["--app", "myapp"],
        _runtime({"default": _target("default")}),
        context=ApplicationInvocationContext(
            headers={"X-Identity": "opaque-secret"}, provenance="installed-mcp"
        ),
    )
    assert code == 0
    assert payload["context"]["headers"] == {"x-identity": "opaque-secret"}


def test_resolve_rejects_invalid_auth_contract(capsys) -> None:
    code, payload, _, _ = _run(
        capsys,
        ["--app", "myapp"],
        _runtime({"default": _target("default", auth_contract="bogus")}),
    )
    assert code == 1
    assert payload["error"] == (
        "Application runtime returned an invalid installed MCP authentication contract."
    )


def test_resolve_never_resolves_or_constructs_app_locally(capsys) -> None:
    with patch(
        "stackemic.runtime.application_service.app_registry.resolve_app",
        side_effect=AssertionError("resolver constructed the app locally"),
    ):
        code, _, _, _ = _run(capsys, ["--app", "myapp"], _runtime({"default": _target("default")}))
    assert code == 0


def test_resolve_reports_missing_server_and_changed_auth_contract(capsys) -> None:
    code, payload, _, _ = _run(
        capsys,
        ["--app", "myapp", "--server", "users"],
        _runtime({"admin": _target("admin")}),
    )
    assert code == 1
    assert "is not exposed by app 'myapp'" in payload["error"]

    code, payload, _, captured = _run(
        capsys,
        [
            "--app",
            "myapp",
            "--server",
            "users",
            "--expect-auth-contract",
            "application-context",
        ],
        _runtime({"users": _target(auth_contract="public")}),
    )
    assert code == 1
    assert payload["error"] == (
        "MCP server 'users' authentication contract changed from "
        "'application-context' to 'public'; restart the installed MCP proxy."
    )
    assert "runtime-secret" not in captured.out + captured.err


def _stdin(monkeypatch, data: bytes) -> None:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))


def test_resolve_reads_context_from_stdin(capsys, monkeypatch) -> None:
    _stdin(
        monkeypatch,
        json.dumps({"headers": {"Authorization": "Bearer app"}, "request_id": "r1"}).encode(),
    )
    received: list[ApplicationInvocationContext] = []

    def targets(*, invocation_context: ApplicationInvocationContext):
        received.append(invocation_context)
        return {"users": _target()}

    with (
        patch(_CLIENT, return_value=SimpleNamespace(mcp_runtime_targets=targets)),
        patch(_LOADER, side_effect=AssertionError("environment context must not be read")),
    ):
        code = resolve.main(["--app", "myapp", "--context-stdin"])

    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert code == 0
    assert received[0].headers["authorization"] == "Bearer app"
    assert received[0].request_id == "r1"
    assert received[0].provenance == "installed-mcp"
    assert out["context"] == {"headers": {"authorization": "Bearer app"}, "request_id": "r1"}


def test_resolve_rejects_oversized_stdin_context(capsys, monkeypatch) -> None:
    _stdin(monkeypatch, b" " * 131073)
    with patch(_CLIENT, side_effect=AssertionError("client must not start")):
        code = resolve.main(["--app", "myapp", "--context-stdin"])
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert code == 1
    assert payload["error"] == "Application context on stdin exceeds 128 KiB."


def test_resolve_reports_invalid_stdin_json(capsys, monkeypatch) -> None:
    _stdin(monkeypatch, b"{not json")
    code = resolve.main(["--app", "myapp", "--context-stdin"])
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert code == 1
    assert payload["version"] == 1
    assert payload["error"]


def test_resolve_writes_only_the_result_line_to_stdout(capsys) -> None:
    def targets(**_kwargs: object) -> dict[str, MCPRuntimeTarget]:
        print("noise", file=sys.stderr)
        return {"users": _target()}

    code, _, _, captured = _run(
        capsys, ["--app", "myapp"], SimpleNamespace(mcp_runtime_targets=targets)
    )
    assert code == 0
    assert len(captured.out.splitlines()) == 1
    assert "noise" in captured.err
