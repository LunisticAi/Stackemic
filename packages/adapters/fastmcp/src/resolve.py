"""Short-lived resolver of one installed MCP runtime target, for the native relay."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from stackemic.adapters.sdk import (
    ApplicationInvocationContext,
    load_application_invocation_context,
)
from stackemic.runtime.application_service import ApplicationRuntimeClient
from stackemic.security.redaction import credential_values_from_headers

from .saved_target import observe_installation, save_target

CONTRACT_VERSION = 1
_MAX_STDIN_CONTEXT_BYTES = 128 * 1024
_AUTH_CONTRACTS = frozenset({"application-context", "runtime-capability", "public"})


class ResolveError(RuntimeError):
    """One resolution failure; its message is shown to the MCP user."""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stackemic-fastmcp-resolve")
    parser.add_argument("--app", required=True)
    parser.add_argument("--server", default=None)
    parser.add_argument("--expect-auth-contract", default=None)
    parser.add_argument("--context-stdin", action="store_true")
    parser.add_argument(
        "--save-target",
        type=Path,
        default=None,
        help="Write the resolved target to this file for the next relay",
    )
    args = parser.parse_args(argv)
    try:
        payload = _resolve(args)
    except (ResolveError, RuntimeError, ValueError) as exc:
        _emit({"version": CONTRACT_VERSION, "error": str(exc)})
        return 1
    _emit(payload)
    return 0


def _context(context_stdin: bool) -> ApplicationInvocationContext:
    if not context_stdin:
        return load_application_invocation_context(provenance="installed-mcp")
    raw = sys.stdin.buffer.read(_MAX_STDIN_CONTEXT_BYTES + 1)
    if len(raw) > _MAX_STDIN_CONTEXT_BYTES:
        raise ResolveError("Application context on stdin exceeds 128 KiB.")
    return ApplicationInvocationContext.from_payload(
        json.loads(raw or b"{}"), provenance="installed-mcp"
    )


def _resolve(args: argparse.Namespace) -> dict[str, Any]:
    app_name: str = args.app
    installation = observe_installation(app_name) if args.save_target is not None else None
    context = _context(args.context_stdin)
    client = ApplicationRuntimeClient(app_name=app_name)
    servers = client.mcp_runtime_targets(invocation_context=context)
    if not servers:
        raise ResolveError(f"Installed app '{app_name}' does not expose an MCP server.")
    available = ", ".join(sorted(servers))
    if args.server is not None:
        server_name: str = args.server
        if server_name not in servers:
            raise ResolveError(
                f"MCP server '{server_name}' is not exposed by app "
                f"'{app_name}'. Available: [{available}]"
            )
    elif len(servers) == 1:
        server_name = next(iter(servers))
    else:
        raise ResolveError(
            f"App '{app_name}' exposes multiple MCP servers; "
            f"select one with --server. Available: [{available}]"
        )

    target = servers[server_name]
    if target.auth_contract == "application-context" and not credential_values_from_headers(
        context.headers
    ):
        raise ResolveError(
            f"MCP server '{server_name}' requires an application "
            "credential context before the installed proxy can start. Run stackemic mcp setup, "
            'or open its endpoints with api.fastmcp.server(access="public").'
        )
    if target.auth_contract not in _AUTH_CONTRACTS:
        raise ResolveError(
            "Application runtime returned an invalid installed MCP authentication contract."
        )
    expected = args.expect_auth_contract
    if expected is not None and target.auth_contract != expected:
        raise ResolveError(
            f"MCP server '{server_name}' authentication contract changed "
            f"from '{expected}' to '{target.auth_contract}'; "
            "restart the installed MCP proxy."
        )
    if installation is not None:
        save_target(
            args.save_target,
            server=server_name,
            target=target,
            runtime_home=client.home,
            installation=installation,
        )
    return {
        "version": CONTRACT_VERSION,
        "server": server_name,
        "auth_contract": target.auth_contract,
        "target": {
            "url": target.url,
            "runtime_id": target.runtime_id,
            "artifact_identity": target.artifact_identity,
            "request_timeout_seconds": target.request_timeout_seconds,
            "headers": dict(target.headers),
        },
        "context": context.to_payload(),
    }


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(main())
