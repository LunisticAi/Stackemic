from __future__ import annotations

import sys
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from uuid import uuid4

from stackemic.adapters.sdk import load_application_invocation_context
from stackemic.console.encoding import write_console_text
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    ApplicationRuntimeStopping,
    infer_app_name,
)
from stackemic.security.redaction import redact_request_text


def main(
    app_name: str | None = None,
    argv: list[str] | tuple[str, ...] | None = None,
) -> int:
    resolved_argv = list(sys.argv[1:] if argv is None else argv)
    application_name: str | None = None
    while resolved_argv:
        option = resolved_argv[0]
        if option == "--app" and app_name is not None:
            break
        if option not in {"--app", "--application"}:
            break
        if len(resolved_argv) < 2:
            write_console_text(sys.stderr, f"{option} requires a value\n")
            return 1
        value = resolved_argv[1]
        if option == "--app":
            app_name = value
        else:
            application_name = value
        resolved_argv = resolved_argv[2:]
    if resolved_argv[:1] == ["--"]:
        resolved_argv = resolved_argv[1:]
    name = app_name or _detect_app_name()
    generated_key: str | None = None
    try:
        invocation_context = load_application_invocation_context(provenance="installed-cli")
        runtime = ApplicationRuntimeClient(app_name=name)
        runtime.ensure_running()
        # Only this process survives a lost runtime connection, so it makes the key that
        # an idempotent command uses by default.
        if "idempotency-key" not in invocation_context.headers:
            generated_key = str(uuid4())
            invocation_context = replace(
                invocation_context,
                headers={**invocation_context.headers, "idempotency-key": generated_key},
            )
        if application_name is None:
            result = runtime.invoke_cli(
                resolved_argv,
                invocation_context=invocation_context,
            )
        else:
            result = runtime.invoke_cli(
                resolved_argv,
                invocation_context=invocation_context,
                application=application_name,
            )
    except RuntimeError as exc:
        write_console_text(sys.stderr, f"Error: {exc}\n")
        if generated_key is not None and _result_is_unknown(exc, resolved_argv):
            write_console_text(
                sys.stderr,
                "If this command has the --idempotency-key option, retry it safely with: "
                f"--idempotency-key {generated_key}\n",
            )
        return 1
    request = invocation_context.build_transport_request()
    stdout = redact_request_text(request, result.stdout)
    stderr = redact_request_text(request, result.stderr)
    if stdout:
        write_console_text(sys.stdout, stdout)
    if stderr:
        write_console_text(sys.stderr, stderr)
    return result.exit_code


def _result_is_unknown(error: RuntimeError, argv: list[str]) -> bool:
    """Whether the command may have run with the generated key before the error."""

    if any(item.split("=", 1)[0] == "--idempotency-key" for item in argv):
        return False
    # A retryable error means that the command did not start, except when the runtime
    # stopped during the request.
    return not getattr(error, "retryable", False) or isinstance(error, ApplicationRuntimeStopping)


def _detect_app_name() -> str:
    script = Path(sys.argv[0]).name.removesuffix(".exe")
    owners: set[str] = set()
    for distribution in metadata.distributions():
        entries = tuple(distribution.entry_points)
        if any(
            entry.group == "console_scripts"
            and entry.name == script
            and entry.value == "stackemic.adapters.cli.launcher:main"
            for entry in entries
        ):
            owners.update(entry.name for entry in entries if entry.group == "stackemic.apps")
    if len(owners) > 1:
        raise RuntimeError(f"CLI command {script!r} has multiple application owners.")
    return next(iter(owners)) if owners else infer_app_name()
