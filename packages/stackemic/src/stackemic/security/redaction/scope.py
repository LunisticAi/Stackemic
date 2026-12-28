"""Request redaction scopes and public error redaction helpers."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from io import StringIO
from typing import Any, Iterator

from .credentials import request_credential_values
from .logging import _install_redacting_log_record_factory
from .output import _acquire_output_routers, _release_output_routers, _RequestOutputState
from .state import (
    _ACTIVE_LOG_SECRETS,
    _ACTIVE_STDERR_REDACTOR,
    _ACTIVE_STDERR_TARGET,
    _ACTIVE_STDOUT_REDACTOR,
    _ACTIVE_STDOUT_TARGET,
    _register_active_process_secrets,
    _unregister_active_process_secrets,
)


@contextmanager
def request_redaction_scope(request: Any | None) -> Iterator[None]:
    """Redact request credentials from logs and process output in this context."""
    _install_redacting_log_record_factory()
    router_lease = _acquire_output_routers()
    secrets = request_credential_values(request)
    _register_active_process_secrets(secrets)
    token = _ACTIVE_LOG_SECRETS.set(secrets)
    stdout_state = _RequestOutputState()
    stderr_state = _RequestOutputState()
    stdout_redactor_token = _ACTIVE_STDOUT_REDACTOR.set(stdout_state)
    stderr_redactor_token = _ACTIVE_STDERR_REDACTOR.set(stderr_state)
    try:
        yield
    finally:
        active_error = sys.exc_info()[1]
        cleanup_errors: list[BaseException] = []
        cleanup_actions = (
            stdout_state.finish,
            stderr_state.finish,
            lambda: _ACTIVE_STDERR_REDACTOR.reset(stderr_redactor_token),
            lambda: _ACTIVE_STDOUT_REDACTOR.reset(stdout_redactor_token),
            lambda: _ACTIVE_LOG_SECRETS.reset(token),
            lambda: _unregister_active_process_secrets(secrets),
            lambda: _release_output_routers(router_lease),
        )
        for cleanup in cleanup_actions:
            try:
                cleanup()
            except BaseException as exc:
                cleanup_errors.append(exc)
        if cleanup_errors and active_error is None:
            raise cleanup_errors[0]
        if cleanup_errors and active_error is not None and hasattr(active_error, "add_note"):
            active_error.add_note(
                "Stackemic output finalization also failed with "
                f"{type(cleanup_errors[0]).__name__}."
            )


@contextmanager
def request_output_capture(
    request: Any | None,
) -> Iterator[tuple[StringIO, StringIO]]:
    """Capture only this request's redacted output without global redirection."""

    stdout = StringIO()
    stderr = StringIO()
    stdout_token = _ACTIVE_STDOUT_TARGET.set(stdout)
    stderr_token = _ACTIVE_STDERR_TARGET.set(stderr)
    try:
        with request_redaction_scope(request):
            yield stdout, stderr
    finally:
        _ACTIVE_STDERR_TARGET.reset(stderr_token)
        _ACTIVE_STDOUT_TARGET.reset(stdout_token)
