from __future__ import annotations

import io
import json
import logging
import sys
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
import structlog
from stackemic.runtime.http import request_logging
from stackemic.security.redaction import (
    REDACTED_CREDENTIAL,
    redact_rendered_log,
    request_redaction_scope,
)

SECRET = "request-secret-1234"


def _request() -> SimpleNamespace:
    return SimpleNamespace(headers={"authorization": f"Bearer {SECRET}"})


def _record(msg: object, *args: object) -> logging.LogRecord:
    return logging.getLogger("stackemic.tests.redaction").makeRecord(
        "stackemic.tests.redaction",
        logging.WARNING,
        __file__,
        1,
        msg,
        args,
        None,
    )


class _Holder:
    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return f"_Holder({self.value!r})"


@pytest.fixture
def structlog_reset() -> Iterator[None]:
    structlog.reset_defaults()
    try:
        yield
    finally:
        structlog.reset_defaults()


def test_dict_message_stays_a_dict_with_nested_credentials_redacted() -> None:
    message = {
        "event": "event",
        "detail": SECRET,
        "nested": {"token": f"Bearer {SECRET}", "items": [SECRET, ("ok", SECRET)]},
        "count": 3,
    }

    with request_redaction_scope(_request()):
        record = _record(message)

    assert isinstance(record.msg, dict)
    assert record.msg == {
        "event": "event",
        "detail": REDACTED_CREDENTIAL,
        "nested": {
            "token": REDACTED_CREDENTIAL,
            "items": [REDACTED_CREDENTIAL, ("ok", REDACTED_CREDENTIAL)],
        },
        "count": 3,
    }
    assert message["detail"] == SECRET


def test_leaf_objects_keep_their_type_unless_they_render_a_credential() -> None:
    clean = _Holder("public")
    leaking = _Holder(SECRET)

    with request_redaction_scope(_request()):
        record = _record({"event": "event", "clean": clean, "leaking": leaking})

    assert record.msg["clean"] is clean
    assert record.msg["leaking"] == f"_Holder({REDACTED_CREDENTIAL})"


def test_string_message_and_arguments_are_redacted_as_text() -> None:
    with request_redaction_scope(_request()):
        record = _record(f"policy rejected {SECRET} for %s", SECRET)

    assert record.msg == f"policy rejected {REDACTED_CREDENTIAL} for %s"
    assert record.args == (REDACTED_CREDENTIAL,)
    assert SECRET not in record.getMessage()


def test_non_container_message_is_rendered_and_redacted() -> None:
    with request_redaction_scope(_request()):
        record = _record(RuntimeError(f"failed with {SECRET}"))

    assert record.msg == f"failed with {REDACTED_CREDENTIAL}"


def test_dict_message_is_unchanged_without_active_secrets() -> None:
    message = {"event": "event", "detail": SECRET}

    record = _record(message)

    assert record.msg is message


def test_redact_rendered_log_replaces_active_credentials_only() -> None:
    assert redact_rendered_log(None, "warning", f"x {SECRET}") == f"x {SECRET}"
    with request_redaction_scope(_request()):
        assert redact_rendered_log(None, "warning", f"x {SECRET}") == (f"x {REDACTED_CREDENTIAL}")


def test_structlog_processor_formatter_renders_redacted_event_dict(
    structlog_reset: None,
) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(processor=structlog.processors.JSONRenderer())
    )
    logger = logging.getLogger("stackemic.tests.redaction.structlog")
    logger.addHandler(handler)
    logger.propagate = False
    structlog.configure(
        processors=[structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    errors = io.StringIO()
    original_stderr = sys.stderr
    sys.stderr = errors
    try:
        with request_redaction_scope(_request()):
            structlog.get_logger(logger.name).warning(
                "event", detail=SECRET, nested={"token": SECRET}
            )
    finally:
        sys.stderr = original_stderr
        logger.removeHandler(handler)

    assert "Logging error" not in errors.getvalue()
    assert json.loads(stream.getvalue()) == {
        "event": "event",
        "detail": REDACTED_CREDENTIAL,
        "nested": {"token": REDACTED_CREDENTIAL},
    }


@pytest.fixture
def stackemic_logging(structlog_reset: None) -> Iterator[None]:
    stackemic_logger = logging.getLogger("stackemic")
    previous_handlers = list(stackemic_logger.handlers)
    previous_level = stackemic_logger.level
    for handler in previous_handlers:
        stackemic_logger.removeHandler(handler)
    try:
        yield
    finally:
        for handler in list(stackemic_logger.handlers):
            stackemic_logger.removeHandler(handler)
        for handler in previous_handlers:
            stackemic_logger.addHandler(handler)
        stackemic_logger.setLevel(previous_level)


def test_configure_logging_json_pipeline_redacts_event_values(
    stackemic_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    request_logging.configure_logging(json_format=True)
    logger = structlog.get_logger("stackemic.tests.redaction.pipeline")
    with request_redaction_scope(_request()):
        logger.warning("event", detail=SECRET, holder=_Holder(SECRET))

    captured = capsys.readouterr()
    assert "Logging error" not in captured.err
    assert SECRET not in captured.out
    line = json.loads(captured.out)
    assert line["event"] == "event"
    assert line["detail"] == REDACTED_CREDENTIAL
    assert line["holder"] == f"_Holder({REDACTED_CREDENTIAL})"


def test_configure_logging_console_pipeline_redacts_rendered_tracebacks(
    stackemic_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    request_logging.configure_logging(json_format=False)
    logger = structlog.get_logger("stackemic.tests.redaction.pipeline")
    with request_redaction_scope(_request()):
        try:
            raise RuntimeError(f"failed with {SECRET}")
        except RuntimeError:
            logger.exception("failure")

    captured = capsys.readouterr()
    assert "Logging error" not in captured.err
    assert "RuntimeError" in captured.out
    assert f"failed with {REDACTED_CREDENTIAL}" in captured.out
    assert SECRET not in captured.out


def _logging_middleware() -> request_logging.RequestLoggingMiddleware:
    async def app(scope, receive, send) -> None:
        del scope, receive, send

    return request_logging.RequestLoggingMiddleware(app)


def test_request_logs_use_stdlib_logging_while_structlog_is_unconfigured(
    structlog_reset: None,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    middleware = _logging_middleware()

    with caplog.at_level(logging.INFO, logger="stackemic.requests"):
        middleware._log("info", "Request completed", {"status_code": 200})

    records = [record for record in caplog.records if record.name == "stackemic.requests"]
    assert [record.getMessage() for record in records] == ["Request completed"]
    assert records[0].status_code == 200
    # An unconfigured structlog prints to stdout and bypasses logging handlers.
    assert "Request completed" not in capsys.readouterr().out


def test_request_logs_use_structlog_once_logging_is_configured(
    stackemic_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    middleware = _logging_middleware()
    request_logging.configure_logging(json_format=True)

    with request_redaction_scope(_request()):
        middleware._log("info", "Request completed", {"detail": SECRET})

    line = json.loads(capsys.readouterr().out)
    assert line["event"] == "Request completed"
    assert line["logger"] == "stackemic.requests"
    assert line["detail"] == REDACTED_CREDENTIAL
