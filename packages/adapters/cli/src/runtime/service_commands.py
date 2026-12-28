"""Commands whose endpoint runs in the runtime service instead of the CLI worker.

The worker parses the arguments and prints the result. The service, which owns
the node network and other process-wide resources, executes the endpoint.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from stackemic.adapters.sdk import (
    ApplicationInvocationContext,
    ServiceOperations,
    to_json_compatible,
)

from ..errors import CliInvocationError
from ..projection.mapping import CliRouteMapping
from ..workspace import bind_cli_workspace, current_cli_workspace
from .invocation import invoke_command


def request_service_command(
    run: ServiceOperations,
    *,
    application: str,
    mapping: CliRouteMapping,
    kwargs: Mapping[str, Any],
    output: str | None,
    invocation_context: ApplicationInvocationContext,
) -> str:
    """Send one parsed command to the runtime service and return its rendered result."""

    reply = run(
        {
            "application": application,
            "command": tuple(mapping.command),
            "route_id": _route_id(mapping),
            "kwargs": dict(kwargs),
            "output": output,
            "workspace": str(current_cli_workspace()),
            "application_context": invocation_context.to_payload(),
        }
    )
    if "exit_code" in reply:
        raise SystemExit(reply["exit_code"])
    error = reply.get("error")
    if error is not None:
        raise CliInvocationError(
            error["message"],
            status=error["status"],
            code=error["code"],
            details=error["details"],
        )
    return str(reply["result"])


async def run_service_command(bundle: Any, operation: Mapping[str, Any]) -> dict[str, Any]:
    """Run one command that a CLI worker parsed, and return plain values for its reply."""

    try:
        mapping = _service_mapping(bundle, operation)
        with bind_cli_workspace(operation["workspace"]):
            result = await invoke_command(
                mapping=mapping,
                kwargs=dict(operation["kwargs"]),
                ctx=bundle.ctx,
                output=operation["output"],
                invocation_context=ApplicationInvocationContext.from_payload(
                    operation["application_context"], provenance="installed-cli"
                ),
            )
    except CliInvocationError as exc:
        return {
            "error": {
                "message": str(exc),
                "status": exc.status,
                "code": exc.code,
                "details": to_json_compatible(exc.details),
            }
        }
    except SystemExit as exc:
        # An endpoint that exits ends its command, never the service.
        return {"exit_code": exc.code if isinstance(exc.code, int) else int(exc.code is not None)}
    return {"result": result}


def _service_mapping(bundle: Any, operation: Mapping[str, Any]) -> CliRouteMapping:
    command = tuple(operation["command"])
    for mapping in bundle.application_mappings.get(operation["application"], ()):
        if (
            tuple(mapping.command) == command
            and mapping.enabled
            and mapping.run_in == "service"
            and _route_id(mapping) == operation["route_id"]
        ):
            found: CliRouteMapping = mapping
            return found
    raise CliInvocationError(
        f"The runtime service no longer publishes the command {' '.join(command)!r}. "
        "Run the command again.",
        status=409,
        code="service_command_changed",
    )


def _route_id(mapping: CliRouteMapping) -> str:
    return str(getattr(mapping.route_spec, "id", "") or "")


__all__ = ["request_service_command", "run_service_command"]
