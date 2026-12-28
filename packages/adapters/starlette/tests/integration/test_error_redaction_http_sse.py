from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import NoReturn

import pytest
from stackemic import STREAM

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import GET, BaseModel, Stack

from ._helpers import make_public_app


def _request_completion_logs(caplog, capsys) -> str:
    stdout_lines = capsys.readouterr().out.splitlines()
    lines = [line for line in stdout_lines if "Request completed" in line]
    for record in caplog.records:
        message = record.getMessage()
        if record.name != "stackemic.requests" or "Request completed" not in message:
            continue
        fields = " ".join(
            f"{key}={value}"
            for key in ("failure_code", "exception_type", "exception_message")
            if (value := getattr(record, key, None)) is not None
        )
        lines.append(f"{message} {fields}".rstrip())
    return "\n".join(lines)


def _log_field_present(logs: str, key: str, value: str) -> bool:
    return any(
        pattern in logs
        for pattern in (
            f"{key}={value}",
            f'"{key}": "{value}"',
            f"'{key}': '{value}'",
        )
    )


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_http_500_is_redacted_by_default(caplog):
    class HTTPRedaction(Stack(BaseModel)):
        __tablename__ = "http_redaction_contract"

        @GET("boom")
        def boom(self) -> NoReturn:
            raise ValueError("secret-http-details")

    app = make_public_app("http-redaction", stacks=[HTTPRedaction], prefix="/api")
    client = TestClient(app.app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="stackemic.core.execution.pipeline"):
        response = client.get("/api/http_redaction_contract/boom")

    assert response.status_code == 500
    payload = response.json()
    assert payload["detail"]["code"] == "internal_error"
    assert payload["detail"]["message"] == "Internal server error"
    assert payload["detail"]["http_method"] == "GET"
    assert payload["detail"]["route"] == "/api/http_redaction_contract/boom"
    assert payload["detail"]["method"] == "boom"
    assert "secret-http-details" not in json.dumps(payload)
    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "") == "stackemic.request.error"
    )
    assert record.failure_code == "unhandled_exception"
    assert record.exception_type == "ValueError"


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_http_500_includes_details_in_debug_mode():
    class HTTPDebug(Stack(BaseModel)):
        __tablename__ = "http_redaction_debug_contract"

        @GET("boom")
        def boom(self) -> NoReturn:
            raise ValueError("secret-debug-details")

    app = make_public_app(
        "http-redaction-debug",
        stacks=[HTTPDebug],
        prefix="/api",
        debug_errors=True,
    )
    client = TestClient(app.app, raise_server_exceptions=False)

    response = client.get("/api/http_redaction_debug_contract/boom")

    assert response.status_code == 500
    payload = response.json()
    assert payload["detail"]["code"] == "stackemic_error"
    assert payload["detail"]["message"] == "secret-debug-details"
    assert payload["detail"]["http_method"] == "GET"
    assert payload["detail"]["route"] == "/api/http_redaction_debug_contract/boom"
    assert payload["detail"]["method"] == "boom"
    assert "traceback" in payload["detail"]


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_http_500_includes_details_by_default_in_dev_mode():
    class HTTPDevDebug(Stack(BaseModel)):
        __tablename__ = "http_redaction_dev_debug_contract"

        @GET("boom")
        def boom(self) -> NoReturn:
            raise ValueError("secret-dev-details")

    app = make_public_app(
        "http-redaction-dev-debug",
        stacks=[HTTPDevDebug],
        prefix="/api",
        mode="dev",
    )
    client = TestClient(app.app, raise_server_exceptions=False)

    response = client.get("/api/http_redaction_dev_debug_contract/boom")

    assert response.status_code == 500
    payload = response.json()
    assert payload["detail"]["message"] == "secret-dev-details"
    assert "traceback" in payload["detail"]


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_http_500_completion_log_includes_exception_details_in_dev_mode(caplog, capsys):
    class HTTPDevLogDebug(Stack(BaseModel)):
        __tablename__ = "http_redaction_dev_log_debug_contract"

        @GET("boom")
        def boom(self) -> NoReturn:
            raise ValueError("secret-dev-log-details")

    app = make_public_app(
        "http-redaction-dev-log-debug",
        stacks=[HTTPDevLogDebug],
        prefix="/api",
        mode="dev",
    )
    client = TestClient(app.app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="stackemic.requests"):
        response = client.get("/api/http_redaction_dev_log_debug_contract/boom")

    assert response.status_code == 500
    logs = _request_completion_logs(caplog, capsys)
    assert "Request completed" in logs
    assert _log_field_present(logs, "failure_code", "unhandled_exception")
    assert _log_field_present(logs, "exception_type", "ValueError")
    assert _log_field_present(logs, "exception_message", "secret-dev-log-details")


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_http_500_explicit_false_redacts_in_dev_mode(caplog, capsys):
    class HTTPDevRedaction(Stack(BaseModel)):
        __tablename__ = "http_redaction_dev_override_contract"

        @GET("boom")
        def boom(self) -> NoReturn:
            raise ValueError("secret-dev-override-details")

    app = make_public_app(
        "http-redaction-dev-override",
        stacks=[HTTPDevRedaction],
        prefix="/api",
        mode="dev",
        debug_errors=False,
    )
    client = TestClient(app.app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="stackemic.requests"):
        response = client.get("/api/http_redaction_dev_override_contract/boom")

    assert response.status_code == 500
    payload = response.json()
    assert payload["detail"]["message"] == "Internal server error"
    assert "traceback" not in payload["detail"]
    assert "secret-dev-override-details" not in json.dumps(payload)
    logs = _request_completion_logs(caplog, capsys)
    assert "Request completed" in logs
    assert _log_field_present(logs, "failure_code", "unhandled_exception")
    assert not _log_field_present(logs, "exception_type", "ValueError")
    assert "secret-dev-override-details" not in logs


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_sse_error_frame_is_redacted_by_default(caplog):
    class SSERedaction(Stack(BaseModel)):
        __tablename__ = "sse_redaction_contract"

        @STREAM
        @GET("stream")
        async def stream(self) -> AsyncIterator[dict[str, object]]:
            yield {"step": 1}
            # Fails inside the handler without an explicit raise in analyzer source.
            yield {"bad": int("not-a-number")}

    app = make_public_app("sse-redaction", stacks=[SSERedaction], prefix="/api")
    client = TestClient(app.app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.serve.execution.streaming"):
        with client.stream("GET", "/api/sse_redaction_contract/stream") as response:
            assert response.status_code == 200
            lines = list(response.iter_lines())

    text = "\n".join(lines)
    assert "event: error" in text
    assert "internal_error" in text
    assert "Internal server error" in text
    assert '"http_method": "GET"' in text
    assert '"method": "stream"' in text
    assert "set(" not in text
    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "") == "stackemic.request.error"
    )
    assert record.phase == "streaming"
    assert record.failure_code == "unhandled_exception"
