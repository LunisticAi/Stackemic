from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO, TextIOWrapper
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from stackemic.core.contracts.workspace import WORKSPACE_PATH_HEADERS
from stackemic.core.errors import DatabaseBusyError, PermissionDeniedError, StackemicError
from stackemic.runtime.http.request_logging import (
    build_error_event,
    get_request_failure_code,
    log_error_event,
    set_request_debug_errors,
    set_request_exception_details,
    set_request_failure_code,
)
from stackemic.security.redaction import (
    credential_values_from_headers,
    redact_credentials,
    redact_request_error,
    redact_request_value,
    request_credential_values,
    request_output_capture,
    request_redaction_scope,
)
from stackemic.security.redaction import output as redaction_output
from stackemic.security.redaction import state as redaction_state


class _Request:
    def __init__(self) -> None:
        self.scope = {"state": {"request_id": "req-123"}, "path": "/items"}
        self.state = SimpleNamespace()
        self.method = "GET"
        self.url = SimpleNamespace(path="/items")


def test_redact_request_error_keeps_no_arg_subclass_and_original() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer sensitive-token-123"}
    error = DatabaseBusyError()
    error.details["context"] = {"token": "sensitive-token-123"}

    redacted = redact_request_error(request, error)

    assert type(redacted) is DatabaseBusyError
    assert redacted is not error
    assert redacted.status == 503
    assert redacted.code == "database_busy"
    assert redacted.details == {"retryable": True, "context": {"token": "[REDACTED]"}}
    assert error.details["context"]["token"] == "sensitive-token-123"


def test_redact_request_error_keeps_permission_error_subclass() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer sensitive-token-123"}
    error = PermissionDeniedError("Blocked sensitive-token-123")

    redacted = redact_request_error(request, error)

    assert type(redacted) is PermissionDeniedError
    assert redacted.status == 403
    assert str(redacted) == "Blocked [REDACTED]"
    assert str(error) == "Blocked sensitive-token-123"


def test_redact_request_error_keeps_keyword_only_subclass_fields() -> None:
    class KeywordError(StackemicError):
        status = 409
        code = "inactive"

        def __init__(self, *, reason: str) -> None:
            super().__init__(f"Inactive: {reason}", details={"reason": reason})
            self.reason = reason

    request = _Request()
    request.headers = {"Authorization": "Bearer sensitive-token-123"}
    error = KeywordError(reason="sensitive-token-123")

    redacted = redact_request_error(request, error)

    assert type(redacted) is KeywordError
    assert redacted.status == 409
    assert redacted.code == "inactive"
    assert str(redacted) == "Inactive: [REDACTED]"
    assert redacted.reason == "[REDACTED]"
    assert redacted.details == {"reason": "[REDACTED]"}
    assert str(error) == "Inactive: sensitive-token-123"
    assert error.reason == "sensitive-token-123"


def test_set_and_get_request_failure_code_sync_scope_and_state() -> None:
    request = _Request()
    set_request_failure_code(request, " validation_failed ")
    assert request.scope["state"]["failure_code"] == "validation_failed"
    assert request.state.failure_code == "validation_failed"
    assert get_request_failure_code(request) == "validation_failed"


def test_request_exception_details_require_debug_errors() -> None:
    request = _Request()

    set_request_exception_details(request, RuntimeError("hidden"))
    assert "exception_type" not in request.scope["state"]
    assert not hasattr(request.state, "exception_type")

    set_request_debug_errors(request, True)
    set_request_exception_details(request, RuntimeError("visible"))

    assert request.scope["state"]["exception_type"] == "RuntimeError"
    assert request.scope["state"]["exception_message"] == "visible"
    assert request.state.exception_type == "RuntimeError"
    assert request.state.exception_message == "visible"


def test_build_error_event_contains_canonical_keys() -> None:
    request = _Request()
    set_request_failure_code(request, "request_timeout")

    class _Route:
        owner = "Items"
        method_name = "list"
        path = "/items"
        http_method = "GET"

    event = build_error_event(
        request=request,
        route_spec=_Route(),
        failure_code="request_timeout",
        status_code=504,
        phase="streaming",
        exc=RuntimeError("boom"),
    )

    for key in (
        "event",
        "phase",
        "request_id",
        "failure_code",
        "http_method",
        "path",
        "route_owner",
        "route_method",
        "status_code",
        "exception_type",
        "exception_message",
    ):
        assert key in event
    assert event["event"] == "stackemic.request.error"
    assert event["request_id"] == "req-123"
    assert event["failure_code"] == "request_timeout"
    assert event["exception_type"] == "RuntimeError"
    assert event["exception_message"] == "boom"


def test_build_error_event_stores_exception_details_for_debug_server_errors() -> None:
    request = _Request()
    set_request_debug_errors(request, True)

    build_error_event(
        request=request,
        route_spec=None,
        failure_code="unhandled_exception",
        status_code=500,
        phase="http",
        exc=ValueError("visible-boom"),
    )

    assert request.scope["state"]["exception_type"] == "ValueError"
    assert request.scope["state"]["exception_message"] == "visible-boom"


def test_error_observability_redacts_request_credentials(
    caplog,
) -> None:
    request = _Request()
    request.headers = {
        "Authorization": "Bearer audit-secret",
        "X-Custom-Credential": "custom-secret",
    }
    set_request_debug_errors(request, True)
    exc = RuntimeError("rejected audit-secret from Bearer audit-secret and custom-secret")

    event = build_error_event(
        request=request,
        route_spec=None,
        failure_code="permission_denied",
        status_code=500,
        phase="pipeline",
        exc=exc,
    )
    with caplog.at_level("ERROR"):
        log_error_event(logging.getLogger(__name__), event, exc=exc)

    rendered = " ".join(record.getMessage() for record in caplog.records)
    assert "audit-secret" not in rendered
    assert "custom-secret" not in rendered
    assert "audit-secret" not in event["exception_message"]
    assert "custom-secret" not in event["exception_message"]
    assert request.scope["state"]["exception_message"] == (
        "rejected [REDACTED] from [REDACTED] and [REDACTED]"
    )


def test_credential_redaction_handles_auth_whitespace_without_short_value_corruption() -> None:
    secrets = credential_values_from_headers(
        {
            "Authorization": "Bearer\tsecret-one",
            "X-Secondary": "Bearer    secret-two",
            "X-API-Key": "A",
        }
    )

    rendered = redact_credentials(
        "rejected secret-one and secret-two; key=A; payload=DATA",
        secrets,
    )

    assert "secret-one" not in rendered
    assert "secret-two" not in rendered
    assert "key=[REDACTED]" in rendered
    assert "payload=DATA" in rendered


@pytest.mark.parametrize("header", WORKSPACE_PATH_HEADERS)
def test_credential_redaction_keeps_workspace_path_headers_readable(header: str) -> None:
    workspace = "/home/user/projects/shop"
    secrets = credential_values_from_headers(
        {
            header: workspace,
            "X-Stackemic-Runtime-Token": "runtime-token-value",
            "X-Stackemic-Artifact-Identity": "artifact-identity-value",
        }
    )

    rendered = redact_credentials(
        f"outside the roots ({workspace}); token=runtime-token-value; "
        "identity=artifact-identity-value",
        secrets,
    )

    assert workspace not in secrets
    assert f"outside the roots ({workspace})" in rendered
    assert "token=[REDACTED]" in rendered
    assert "identity=[REDACTED]" in rendered


def test_credential_redaction_treats_workspace_path_headers_with_auth_schemes_as_secrets() -> None:
    secrets = credential_values_from_headers(
        {"x-stackemic-default-workspace-path": "Bearer smuggled-secret"}
    )

    assert "smuggled-secret" in secrets


def test_credential_redaction_treats_arbitrary_application_headers_as_secrets() -> None:
    secrets = credential_values_from_headers(
        {
            "X-Identity": "opaque-secret",
            "X-Display": "DATA",
            "User-Agent": "stackemic-test-client",
        }
    )

    assert "opaque-secret" in secrets
    assert "DATA" in secrets
    assert "stackemic-test-client" not in secrets
    assert (
        redact_credentials("identity=opaque-secret payload=DATA", secrets)
        == "identity=[REDACTED] payload=[REDACTED]"
    )


def test_request_redaction_scope_sanitizes_log_arguments_and_traceback(caplog) -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer logging-secret"}

    with caplog.at_level("ERROR"), request_redaction_scope(request):
        try:
            raise RuntimeError("failed with logging-secret")
        except RuntimeError:
            logging.getLogger(__name__).exception(
                "policy rejected %s",
                "logging-secret",
            )

    assert "logging-secret" not in caplog.text
    assert "[REDACTED]" in caplog.text


def test_request_output_capture_owns_text_and_binary_bulk_writes() -> None:
    request = _Request()
    request.headers = {"X-Identity": "opaque-stream-secret"}

    with request_output_capture(request) as (stdout, stderr):
        sys.stdout.writelines(("stdout=", "opaque-stream-", "secret", "\n"))
        sys.stderr.writelines(("stderr=", "opaque-stream-secret", "\n"))
        sys.stdout.buffer.write(b"stdout-bytes=opaque-stream-secret\n")
        sys.stderr.buffer.writelines((b"stderr-bytes=", b"opaque-stream-", b"secret\n"))
        sys.stdout.write("stdout-split=")
        for character in "opaque-stream-secret":
            sys.stdout.write(character)
        sys.stdout.write("\n")
        sys.stderr.buffer.write(b"stderr-split=")
        for byte in b"opaque-stream-secret":
            sys.stderr.buffer.write(bytes((byte,)))
        sys.stderr.buffer.write(b"\n")

    assert stdout.getvalue() == (
        "stdout=[REDACTED]\nstdout-bytes=[REDACTED]\nstdout-split=[REDACTED]\n"
    )
    assert stderr.getvalue() == (
        "stderr=[REDACTED]\nstderr-bytes=[REDACTED]\nstderr-split=[REDACTED]\n"
    )
    assert (
        redact_request_value(
            request,
            b"\xffDATAopaque-stream-secret\x80",
        )
        == b"\xffDATA[REDACTED]\x80"
    )


def test_serialized_and_escaped_credential_forms_are_redacted() -> None:
    request = _Request()
    secret = 'quote" slash\\ snowman-\u2603'
    request.headers = {"X-Identity": secret}
    rendered = (
        json.dumps(secret),
        json.dumps(secret, ensure_ascii=True),
        repr(secret),
        ascii(secret),
        secret.encode("unicode_escape").decode("ascii"),
    )

    with request_output_capture(request) as (stdout, stderr):
        for value in rendered:
            sys.stdout.write(value + "\n")
            sys.stderr.buffer.write(value.encode() + b"\n")

    for value in rendered:
        assert value not in stdout.getvalue()
        assert value not in stderr.getvalue()
    assert stdout.getvalue().count("[REDACTED]") == len(rendered)
    assert stderr.getvalue().count("[REDACTED]") == len(rendered)


def _run_child_output_probe(kind: str) -> tuple[str, str, str, str]:
    request = _Request()
    secret = f"fake-{kind}-request-credential"
    request.headers = {"Authorization": f"Bearer {secret}"}
    raw_stdout = BytesIO()
    raw_stderr = BytesIO()
    delegated_stdout = TextIOWrapper(raw_stdout, encoding="utf-8", write_through=True)
    delegated_stderr = TextIOWrapper(raw_stderr, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    captured_stdout = ""
    captured_stderr = ""

    def emit() -> None:
        sys.stdout.write(f"stdout={secret}\n")
        sys.stderr.buffer.write(f"stderr={secret}\n".encode())

    sys.stdout = delegated_stdout
    sys.stderr = delegated_stderr
    try:
        with request_output_capture(request) as (stdout, stderr):
            if kind == "thread":
                worker = threading.Thread(target=emit)
                worker.start()
                worker.join()
            elif kind == "executor":
                with ThreadPoolExecutor(max_workers=1) as executor:
                    executor.submit(emit).result()
            elif kind == "to-thread":
                asyncio.run(asyncio.to_thread(emit))
            else:  # pragma: no cover - test helper guard
                raise AssertionError(kind)
        captured_stdout = stdout.getvalue()
        captured_stderr = stderr.getvalue()
    finally:
        delegated_stdout.flush()
        delegated_stderr.flush()
        sys.stdout = original_stdout
        sys.stderr = original_stderr

    return (
        secret,
        raw_stdout.getvalue().decode(),
        raw_stderr.getvalue().decode(),
        captured_stdout + captured_stderr,
    )


def test_child_threads_and_executors_cannot_emit_active_credentials() -> None:
    for kind in ("thread", "executor", "to-thread"):
        secret, process_stdout, process_stderr, request_capture = _run_child_output_probe(kind)
        assert secret not in process_stdout
        assert secret not in process_stderr
        assert secret not in request_capture
        if kind == "to-thread":
            assert request_capture.count("[REDACTED]") == 2
        else:
            assert request_capture == ""
            assert process_stdout == "stdout=[REDACTED]\n"
            assert process_stderr == "stderr=[REDACTED]\n"


def test_child_thread_logging_arguments_and_tracebacks_are_redacted() -> None:
    request = _Request()
    secret = "fake-child-log-credential"
    request.headers = {"Authorization": f"Bearer {secret}"}
    stream = StringIO()
    logger = logging.getLogger("stackemic.redaction.child")
    previous_handlers = logger.handlers[:]
    previous_propagate = logger.propagate
    logger.handlers[:] = [logging.StreamHandler(stream)]
    logger.propagate = False
    logger.setLevel(logging.ERROR)

    def emit() -> None:
        try:
            raise RuntimeError(f"failure={secret}")
        except RuntimeError:
            logger.exception("argument=%s", secret)

    try:
        with request_redaction_scope(request):
            worker = threading.Thread(target=emit)
            worker.start()
            worker.join()
    finally:
        logger.handlers[:] = previous_handlers
        logger.propagate = previous_propagate

    assert secret not in stream.getvalue()
    assert "[REDACTED]" in stream.getvalue()


def test_unrelated_child_output_is_redacted_but_not_request_captured() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer unrelated-request-secret"}
    raw = BytesIO()
    delegate = TextIOWrapper(raw, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout
    sys.stdout = delegate
    try:
        with request_output_capture(request) as (stdout, _stderr):
            worker = threading.Thread(target=lambda: print("ordinary-child-output"))
            worker.start()
            worker.join()
        captured = stdout.getvalue()
    finally:
        delegate.flush()
        sys.stdout = original_stdout

    assert captured == ""
    assert raw.getvalue() == b"ordinary-child-output\n"


def test_process_secret_registry_is_empty_after_repeated_and_failing_scopes() -> None:
    for index in range(25):
        request = _Request()
        request.headers = {"Authorization": f"Bearer repeated-secret-{index}"}
        try:
            with request_redaction_scope(request):
                if index % 2:
                    raise RuntimeError("scope failed")
        except RuntimeError:
            pass

    assert redaction_state._ACTIVE_PROCESS_SECRET_COUNTS == {}


def test_contextless_child_split_writes_redact_every_serialized_boundary() -> None:
    request = _Request()
    secret = 'split"slash\\snowman-☃'
    request.headers = {"X-Identity": secret}
    serialized = json.dumps(secret, ensure_ascii=True)[1:-1]
    raw_stdout = BytesIO()
    raw_stderr = BytesIO()
    delegated_stdout = TextIOWrapper(raw_stdout, encoding="utf-8", write_through=True)
    delegated_stderr = TextIOWrapper(raw_stderr, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout
    original_stderr = sys.stderr

    def emit_text(boundary: int) -> None:
        sys.stdout.write("text=")
        sys.stdout.write(serialized[:boundary])
        sys.stdout.write(serialized[boundary:])
        sys.stdout.write("\n")

    def emit_binary(boundary: int) -> None:
        encoded = serialized.encode()
        sys.stderr.buffer.write(b"binary=")
        sys.stderr.buffer.write(encoded[:boundary])
        sys.stderr.buffer.write(encoded[boundary:])
        sys.stderr.buffer.write(b"\n")

    sys.stdout = delegated_stdout
    sys.stderr = delegated_stderr
    try:
        with request_output_capture(request) as (captured_stdout, captured_stderr):
            for boundary in range(1, len(serialized)):
                text_worker = threading.Thread(target=emit_text, args=(boundary,))
                binary_worker = threading.Thread(target=emit_binary, args=(boundary,))
                text_worker.start()
                binary_worker.start()
                text_worker.join()
                binary_worker.join()
        assert captured_stdout.getvalue() == ""
        assert captured_stderr.getvalue() == ""
    finally:
        delegated_stdout.flush()
        delegated_stderr.flush()
        sys.stdout = original_stdout
        sys.stderr = original_stderr

    stdout_value = raw_stdout.getvalue().decode()
    stderr_value = raw_stderr.getvalue().decode()
    assert serialized not in stdout_value
    assert serialized not in stderr_value
    assert stdout_value.count("text=[REDACTED]\n") == len(serialized) - 1
    assert stderr_value.count("binary=[REDACTED]\n") == len(serialized) - 1


def test_percent_encoded_decoded_overlapping_and_prefix_secrets_are_redacted() -> None:
    decoded = "opaque/value"
    encoded = quote(decoded, safe="")
    secrets = credential_values_from_headers(
        {
            "X-Encoded": encoded,
            "X-Long": "prefix-secret",
            "X-Short": "prefix",
        }
    )

    rendered = redact_credentials(
        f"decoded={decoded} encoded={encoded} overlap=prefix-secret prefix=prefix",
        secrets,
    )

    assert decoded not in rendered
    assert encoded not in rendered
    assert "prefix-secret" not in rendered
    assert "prefix=prefix" not in rendered
    assert rendered.count("[REDACTED]") == 5


def test_non_secret_escaped_strings_remain_unchanged() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer unrelated-credential"}
    ordinary = r"ordinary\n\t\"escaped\\value"

    with request_output_capture(request) as (stdout, _stderr):
        sys.stdout.write(ordinary)

    assert stdout.getvalue() == ordinary


def test_simultaneous_requests_keep_capture_isolated_and_process_output_safe() -> None:
    secrets = ("first-concurrent-credential", "second-concurrent-credential")
    requests = (_Request(), _Request())
    for request, secret in zip(requests, secrets, strict=True):
        request.headers = {"Authorization": f"Bearer {secret}"}

    raw = BytesIO()
    delegate = TextIOWrapper(raw, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout
    barrier = threading.Barrier(3)
    captures: list[str | None] = [None, None]

    def serve(index: int) -> None:
        with request_output_capture(requests[index]) as (stdout, _stderr):
            barrier.wait()
            sys.stdout.write(f"request-{index}={secrets[index]}\n")
            barrier.wait()
        captures[index] = stdout.getvalue()

    sys.stdout = delegate
    workers = [threading.Thread(target=serve, args=(index,)) for index in range(2)]
    try:
        for worker in workers:
            worker.start()
        barrier.wait()
        unrelated = threading.Thread(
            target=lambda: sys.stdout.write(f"process={secrets[0]}:{secrets[1]}\n")
        )
        unrelated.start()
        unrelated.join()
        barrier.wait()
        for worker in workers:
            worker.join()
    finally:
        delegate.flush()
        sys.stdout = original_stdout

    assert captures == [
        "request-0=[REDACTED]\n",
        "request-1=[REDACTED]\n",
    ]
    process_output = raw.getvalue().decode()
    assert secrets[0] not in process_output
    assert secrets[1] not in process_output
    assert process_output == "process=[REDACTED]:[REDACTED]\n"


def test_process_secret_registration_churn_cannot_expose_a_split_secret() -> None:
    first_request = _Request()
    first_secret = "registration-churn-credential"
    first_request.headers = {"Authorization": f"Bearer {first_secret}"}
    second_request = _Request()
    second_request.headers = {"Authorization": "Bearer overlapping-scope-credential"}
    raw = BytesIO()
    delegate = TextIOWrapper(raw, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout
    prefix_written = threading.Event()
    continue_writing = threading.Event()

    def emit() -> None:
        boundary = len(first_secret) // 2
        sys.stdout.write("split=")
        sys.stdout.write(first_secret[:boundary])
        prefix_written.set()
        assert continue_writing.wait(timeout=5)
        sys.stdout.write(first_secret[boundary:])
        sys.stdout.write("\n")

    sys.stdout = delegate
    try:
        with request_output_capture(first_request):
            worker = threading.Thread(target=emit)
            worker.start()
            assert prefix_written.wait(timeout=5)
            with request_redaction_scope(second_request):
                continue_writing.set()
                worker.join(timeout=5)
                assert not worker.is_alive()
    finally:
        continue_writing.set()
        delegate.flush()
        sys.stdout = original_stdout

    assert first_secret not in raw.getvalue().decode()
    assert raw.getvalue() == b"split=[REDACTED]\n"


def test_contextless_flush_between_split_writes_cannot_expose_secret() -> None:
    request = _Request()
    secret = "flush-boundary-credential"
    request.headers = {"Authorization": f"Bearer {secret}"}
    raw = BytesIO()
    delegate = TextIOWrapper(raw, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout

    def emit() -> None:
        boundary = len(secret) // 2
        sys.stdout.write(secret[:boundary])
        sys.stdout.flush()
        sys.stdout.write(secret[boundary:] + "\n")

    sys.stdout = delegate
    try:
        with request_output_capture(request):
            worker = threading.Thread(target=emit)
            worker.start()
            worker.join(timeout=5)
            assert not worker.is_alive()
    finally:
        delegate.flush()
        sys.stdout = original_stdout

    assert secret not in raw.getvalue().decode()
    assert raw.getvalue() == b"[REDACTED]\n"


def test_cancelled_scope_removes_process_secrets() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer cancelled-request-credential"}

    async def cancel() -> None:
        with request_redaction_scope(request):
            raise asyncio.CancelledError

    try:
        asyncio.run(cancel())
    except asyncio.CancelledError:
        pass

    assert redaction_state._ACTIVE_PROCESS_SECRET_COUNTS == {}


def test_large_concurrent_secret_sets_remain_bounded_under_frequent_writes() -> None:
    requests: list[_Request] = []
    for request_index in range(6):
        request = _Request()
        request.headers = {
            f"X-Secret-{secret_index}": (
                f'request-{request_index}-secret-{secret_index}-quote"slash\\'
            )
            for secret_index in range(16)
        }
        requests.append(request)
        assert len(request_credential_values(request)) <= 16 * 16

    barrier = threading.Barrier(len(requests))
    captures: list[str | None] = [None] * len(requests)

    def serve(index: int) -> None:
        with request_output_capture(requests[index]) as (stdout, _stderr):
            barrier.wait()
            for _ in range(100):
                sys.stdout.write("ordinary-output\n")
        captures[index] = stdout.getvalue()

    started = time.process_time()
    workers = [threading.Thread(target=serve, args=(index,)) for index in range(6)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    elapsed = time.process_time() - started

    assert not any(worker.is_alive() for worker in workers)
    assert captures == ["ordinary-output\n" * 100] * len(requests)
    assert redaction_state._ACTIVE_PROCESS_SECRET_COUNTS == {}
    # Coverage tracing on Python 3.11 needs five times the CPU time of a plain run.
    assert elapsed < 20


def test_streaming_short_secret_respects_boundaries_across_writes() -> None:
    request = _Request()
    request.headers = {"X-API-Key": "A"}

    with request_output_capture(request) as (stdout, _stderr):
        for fragment in ("D", "A", "TA key=", "A"):
            sys.stdout.write(fragment)

    assert stdout.getvalue() == "DATA key=[REDACTED]"


def test_direct_binary_stream_preserves_unmatched_bytes_across_split_secret(
    monkeypatch,
) -> None:
    request = _Request()
    request.headers = {"X-Identity": "opaque-stream-secret"}
    raw = BytesIO()
    delegate = TextIOWrapper(raw, encoding="utf-8", write_through=True)
    original_stdout = sys.stdout
    monkeypatch.setattr(sys, "stdout", delegate)
    try:
        with request_redaction_scope(request):
            sys.stdout.buffer.write(b"\xffDATAopaque-stream-")
            sys.stdout.buffer.write(b"secret\x80")
    finally:
        delegate.flush()
        monkeypatch.setattr(sys, "stdout", original_stdout)

    assert raw.getvalue() == b"\xffDATA[REDACTED]\x80"


def test_output_finalization_failure_cannot_poison_global_or_request_state() -> None:
    class _FailingBuffer:
        def write(self, _value: bytes) -> int:
            raise BrokenPipeError("closed output")

        def flush(self) -> None:
            return None

    class _FailingText:
        encoding = "utf-8"

        def __init__(self) -> None:
            self.buffer = _FailingBuffer()

        def write(self, value: str) -> int:
            return len(value)

        def flush(self) -> None:
            return None

    def exercise(*, handler_failure: bool) -> tuple[BaseException, bytes]:
        request = _Request()
        request.headers = {"X-Identity": "scope-secret"}
        failing_stdout = _FailingText()
        raw_stderr = BytesIO()
        safe_stderr = TextIOWrapper(
            raw_stderr,
            encoding="utf-8",
            write_through=True,
        )
        original_stdout = sys.stdout
        original_stderr = sys.stderr
        caught: BaseException | None = None
        clean_snapshot: tuple[bool, int, object, object, tuple[str, ...]] | None = None
        stderr_value = b""
        sys.stdout = failing_stdout
        sys.stderr = safe_stderr
        try:
            try:
                with request_redaction_scope(request):
                    sys.stdout.write("scope-")
                    sys.stderr.write("scope-")
                    if handler_failure:
                        raise ValueError("handler failed")
            except BaseException as exc:
                caught = exc
            clean_snapshot = (
                sys.stdout is failing_stdout and sys.stderr is safe_stderr,
                dict(redaction_output._OUTPUT_ROUTER_USERS),
                redaction_state._ACTIVE_STDOUT_REDACTOR.get(),
                redaction_state._ACTIVE_STDERR_REDACTOR.get(),
                redaction_state._ACTIVE_LOG_SECRETS.get(),
            )
            safe_stderr.flush()
            stderr_value = raw_stderr.getvalue()
        finally:
            redaction_state._ACTIVE_STDOUT_REDACTOR.set(None)
            redaction_state._ACTIVE_STDERR_REDACTOR.set(None)
            redaction_state._ACTIVE_LOG_SECRETS.set(())
            sys.stdout = original_stdout
            sys.stderr = original_stderr

        assert caught is not None
        assert clean_snapshot == (True, {}, None, None, ())
        return caught, stderr_value

    finalization_error, finalized_stderr = exercise(handler_failure=False)
    assert isinstance(finalization_error, BrokenPipeError)
    assert finalized_stderr == b"[REDACTED]"

    handler_error, finalized_stderr = exercise(handler_failure=True)
    assert isinstance(handler_error, ValueError)
    assert str(handler_error) == "handler failed"
    assert finalized_stderr == b"[REDACTED]"


def test_closed_text_delegate_does_not_replace_successful_request_result() -> None:
    delegate = StringIO()
    replacement = StringIO()
    original_stdout = sys.stdout
    sys.stdout = delegate
    scope = request_redaction_scope(_Request())
    scope.__enter__()
    try:
        sys.stdout = replacement
        delegate.close()
        scope.__exit__(None, None, None)
    finally:
        sys.stdout = original_stdout

    assert replacement.getvalue() == ""


def test_closed_binary_delegate_does_not_fail_request_finalization() -> None:
    class _TextDelegate:
        encoding = "utf-8"

        def __init__(self) -> None:
            self.buffer = BytesIO()

        @property
        def closed(self) -> bool:
            return False

        def write(self, value: str) -> int:
            return self.buffer.write(value.encode())

        def flush(self) -> None:
            self.buffer.flush()

    delegate = _TextDelegate()
    replacement = StringIO()
    original_stdout = sys.stdout
    sys.stdout = delegate
    scope = request_redaction_scope(_Request())
    scope.__enter__()
    try:
        sys.stdout = replacement
        delegate.buffer.close()
        scope.__exit__(None, None, None)
    finally:
        sys.stdout = original_stdout


def test_closed_delegate_does_not_replace_active_endpoint_exception() -> None:
    delegate = StringIO()
    replacement = StringIO()
    original_stdout = sys.stdout
    sys.stdout = delegate
    try:
        try:
            with request_redaction_scope(_Request()):
                sys.stdout = replacement
                delegate.close()
                raise LookupError("endpoint failed")
        except BaseException as exc:
            caught = exc
    finally:
        sys.stdout = original_stdout

    assert isinstance(caught, LookupError)
    assert str(caught) == "endpoint failed"


def test_nested_scopes_release_closed_delegate_without_state_leak() -> None:
    delegate = StringIO()
    replacement = StringIO()
    original_stdout = sys.stdout
    sys.stdout = delegate
    outer = request_redaction_scope(_Request())
    inner = request_redaction_scope(_Request())
    outer.__enter__()
    inner.__enter__()
    try:
        sys.stdout = replacement
        delegate.close()
        inner.__exit__(None, None, None)
        outer.__exit__(None, None, None)
    finally:
        sys.stdout = original_stdout

    assert redaction_state._ACTIVE_PROCESS_SECRET_COUNTS == {}
    assert redaction_state._ACTIVE_STDOUT_REDACTOR.get() is None


def test_anyio_worker_scopes_release_closed_delegate_concurrently() -> None:
    import anyio

    delegate = StringIO()
    replacement = StringIO()
    original_stdout = sys.stdout
    barrier = threading.Barrier(3)
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            with request_redaction_scope(_Request()):
                barrier.wait(timeout=5)
                barrier.wait(timeout=5)
        except BaseException as exc:
            errors.append(exc)

    async def exercise() -> None:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(anyio.to_thread.run_sync, serve)
            tasks.start_soon(anyio.to_thread.run_sync, serve)
            await anyio.to_thread.run_sync(barrier.wait, 5)
            sys.stdout = replacement
            delegate.close()
            await anyio.to_thread.run_sync(barrier.wait, 5)

    sys.stdout = delegate
    try:
        anyio.run(exercise)
    finally:
        sys.stdout = original_stdout

    assert errors == []
    assert redaction_state._ACTIVE_PROCESS_SECRET_COUNTS == {}


def test_capture_replacement_reacquires_new_live_delegate() -> None:
    first = StringIO()
    second = StringIO()
    original_stdout = sys.stdout
    sys.stdout = first
    first_scope = request_redaction_scope(_Request())
    first_scope.__enter__()
    try:
        sys.stdout = second
        first.close()
        first_scope.__exit__(None, None, None)
        with request_redaction_scope(_Request()):
            sys.stdout.write("second-generation\n")
    finally:
        sys.stdout = original_stdout

    assert second.getvalue() == "second-generation\n"


def test_overlapping_scope_generations_restore_only_owned_streams() -> None:
    first = StringIO()
    second = StringIO()
    original_stdout = sys.stdout
    sys.stdout = first
    outer = request_redaction_scope(_Request())
    outer.__enter__()
    try:
        sys.stdout = second
        first.close()
        with request_redaction_scope(_Request()):
            sys.stdout.write("new-generation\n")
        assert sys.stdout is second
        outer.__exit__(None, None, None)
        assert sys.stdout is second
    finally:
        sys.stdout = original_stdout

    assert second.getvalue() == "new-generation\n"


def test_request_using_new_generation_keeps_it_owned_until_request_exit() -> None:
    request = _Request()
    secret = "cross-generation-secret"
    request.headers = {"Authorization": f"Bearer {secret}"}
    first = StringIO()
    second = StringIO()
    original_stdout = sys.stdout
    first_entered = threading.Event()
    second_installed = threading.Event()
    first_write_finished = threading.Event()
    second_exited = threading.Event()

    def serve_first() -> None:
        with request_redaction_scope(request):
            first_entered.set()
            assert second_installed.wait(timeout=5)
            sys.stdout.write(f"first={secret}\n")
            first_write_finished.set()
            assert second_exited.wait(timeout=5)
            sys.stdout.write(f"second={secret}\n")

    sys.stdout = first
    worker = threading.Thread(target=serve_first)
    worker.start()
    try:
        assert first_entered.wait(timeout=5)
        sys.stdout = second
        first.close()
        with request_redaction_scope(_Request()):
            second_installed.set()
            assert first_write_finished.wait(timeout=5)
        second_exited.set()
        worker.join(timeout=5)
        assert not worker.is_alive()
    finally:
        second_exited.set()
        worker.join(timeout=5)
        sys.stdout = original_stdout

    rendered = second.getvalue()
    assert secret not in rendered
    assert rendered == "first=[REDACTED]\nsecond=[REDACTED]\n"


def test_closed_current_stream_acquires_live_interpreter_stream() -> None:
    closed = StringIO()
    closed.close()
    fallback = StringIO()
    original_stdout = sys.stdout
    original_interpreter_stdout = sys.__stdout__
    sys.stdout = closed
    sys.__stdout__ = fallback
    try:
        with request_redaction_scope(_Request()):
            sys.stdout.write("fallback-generation\n")
        assert sys.stdout is fallback
    finally:
        sys.stdout = original_stdout
        sys.__stdout__ = original_interpreter_stdout

    assert fallback.getvalue() == "fallback-generation\n"


def test_output_router_lease_release_is_idempotent() -> None:
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    lease = redaction_output._acquire_output_routers()
    try:
        redaction_output._release_output_routers(lease)
        redaction_output._release_output_routers(lease)
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr

    assert lease.released is True
    assert redaction_output._OUTPUT_ROUTER_USERS == {}


def test_closed_sink_drops_owned_partial_secret_without_rebinding() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer partial-credential-secret"}
    delegate = StringIO()
    replacement = StringIO()
    original_stdout = sys.stdout
    sys.stdout = delegate
    scope = request_redaction_scope(request)
    scope.__enter__()
    try:
        sys.stdout.write("partial-credential-")
        sys.stdout = replacement
        delegate.close()
        scope.__exit__(None, None, None)
    finally:
        sys.stdout = original_stdout

    assert replacement.getvalue() == ""


def test_request_capture_redacts_incomplete_secret_at_scope_boundary() -> None:
    request = _Request()
    request.headers = {"Authorization": "Bearer partial-credential-secret"}

    with request_output_capture(request) as (stdout, _stderr):
        sys.stdout.write("partial-credential-")

    assert stdout.getvalue() == "[REDACTED]"


def test_delegate_close_race_during_flush_is_non_fatal() -> None:
    class _CloseOnFlush(StringIO):
        def flush(self) -> None:
            self.close()
            raise ValueError("flush of closed file")

    delegate = _CloseOnFlush()
    replacement = StringIO()
    original_stdout = sys.stdout
    sys.stdout = delegate
    scope = request_redaction_scope(_Request())
    scope.__enter__()
    try:
        sys.stdout = replacement
        scope.__exit__(None, None, None)
    finally:
        sys.stdout = original_stdout
