"""Process log-record redaction hook."""

from __future__ import annotations

import logging
import threading
import traceback
from collections.abc import Mapping
from typing import Any

from .credentials import (
    _credential_byte_patterns,
    _redact_credential_bytes,
    _redact_value,
    redact_credentials,
)
from .state import _active_process_secrets

_LOG_FACTORY_INSTALLED = False
_LOG_FACTORY_LOCK = threading.Lock()
_STRUCTURED_MESSAGE_TYPES = (Mapping, list, tuple, set, frozenset)


def _install_redacting_log_record_factory() -> None:
    global _LOG_FACTORY_INSTALLED
    if _LOG_FACTORY_INSTALLED:
        return
    with _LOG_FACTORY_LOCK:
        if _LOG_FACTORY_INSTALLED:
            return
        previous = logging.getLogRecordFactory()

        def _redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = previous(*args, **kwargs)
            secrets = _active_process_secrets()
            if not secrets:
                return record
            if isinstance(record.msg, _STRUCTURED_MESSAGE_TYPES):
                # Structured messages, such as structlog event dicts, keep their
                # type so the formatter that owns them can still render them.
                record.msg = _redact_value(record.msg, secrets, render_objects=True)
            else:
                record.msg = redact_credentials(record.msg, secrets)
            if record.args:
                record.args = _redact_value(record.args, secrets)
            if record.exc_info:
                record.exc_text = redact_credentials(
                    "".join(traceback.format_exception(*record.exc_info)),
                    secrets,
                )
            return record

        logging.setLogRecordFactory(_redacting_factory)
        _LOG_FACTORY_INSTALLED = True


def redact_rendered_log(_logger: Any, _method_name: str, rendered: Any) -> Any:
    """Redact active request credentials from an already rendered log entry.

    Use it as the last processor of a structlog ``ProcessorFormatter``: text that
    renderers produce after the log record exists, such as tracebacks, cannot be
    redacted when the record is created.
    """

    secrets = _active_process_secrets()
    if not secrets:
        return rendered
    if isinstance(rendered, str):
        return redact_credentials(rendered, secrets)
    if isinstance(rendered, bytes):
        return _redact_credential_bytes(rendered, _credential_byte_patterns(secrets, "utf-8"))
    return _redact_value(rendered, secrets, render_objects=True)
