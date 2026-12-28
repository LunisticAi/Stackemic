"""Core request logging/runtime helpers and middleware."""

from __future__ import annotations

import io
import logging
import re
import sys
import time
import uuid
from contextlib import nullcontext
from contextvars import ContextVar
from typing import Any, Callable, Dict, MutableMapping

from ...core.execution.observability import (
    build_error_event,
    get_request_failure_code,
    log_error_event,
    set_request_debug_errors,
    set_request_exception_details,
    set_request_failure_code,
)
from ...security.redaction import redact_rendered_log

_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def get_request_id() -> str | None:
    return _request_id.get()


try:
    import structlog  # type: ignore[import-not-found]
    from structlog.contextvars import merge_contextvars  # type: ignore[import-not-found]

    STRUCTLOG_AVAILABLE = True
except ImportError:
    structlog = None  # type: ignore
    merge_contextvars = None  # type: ignore
    STRUCTLOG_AVAILABLE = False


def configure_logging(*, level: int = logging.INFO, json_format: bool = True) -> None:
    stackemic_logger = logging.getLogger("stackemic")

    if not STRUCTLOG_AVAILABLE:
        formatter = logging.Formatter(fmt="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(formatter)
        if not _has_stackemic_handler(stackemic_logger):
            stackemic_logger.addHandler(handler)
        stackemic_logger.setLevel(level)
        stackemic_logger.propagate = True
        return

    processor = Callable[[Any, str, MutableMapping[str, Any]], Any]
    shared_processors: list[processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    if json_format:
        renderer: processor = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(
            colors=True,
            exception_formatter=_redacting_exception_formatter(
                structlog.dev.default_exception_formatter
            ),
        )

    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
            redact_rendered_log,
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    if not _has_stackemic_handler(stackemic_logger):
        stackemic_logger.addHandler(handler)
    stackemic_logger.setLevel(level)
    stackemic_logger.propagate = True


def _redacting_exception_formatter(
    default: Callable[[Any, Any], None],
) -> Callable[[Any, Any], None]:
    """Render tracebacks that carry an active credential as redacted plain text.

    Styled tracebacks split values with escape codes, so a credential in them
    cannot be redacted after rendering.
    """

    def format_exception(sio: Any, exc_info: Any) -> None:
        plain = io.StringIO()
        structlog.dev.plain_traceback(plain, exc_info)
        rendered = plain.getvalue()
        redacted = redact_rendered_log(None, "exception", rendered)
        if redacted != rendered:
            sio.write(redacted)
            return
        default(sio, exc_info)

    return format_exception


def _has_stackemic_handler(logger: logging.Logger) -> bool:
    return any(
        isinstance(existing, logging.StreamHandler) and existing.stream is sys.stdout
        for existing in logger.handlers
    )


class RequestIdMiddleware:
    _ALLOWED_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = self._extract_request_id_from_scope(scope) or str(uuid.uuid4())
        scope_state = scope.setdefault("state", {})
        if isinstance(scope_state, dict):
            scope_state["request_id"] = request_id
        request_id_token = _request_id.set(request_id)

        async def send_with_request_id(message: Dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                encoded_request_id = request_id.encode("latin-1")
                replaced = False
                for idx, header in enumerate(headers):
                    if not isinstance(header, tuple) or len(header) != 2:
                        continue
                    key = header[0]
                    if isinstance(key, bytes) and key.lower() == b"x-request-id":
                        headers[idx] = (b"x-request-id", encoded_request_id)
                        replaced = True
                        break
                if not replaced:
                    headers.append((b"x-request-id", encoded_request_id))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            _request_id.reset(request_id_token)

    def _extract_request_id_from_scope(self, scope: Dict[str, Any]) -> str:
        headers = scope.get("headers")
        if not isinstance(headers, list):
            return ""
        for item in headers:
            if not isinstance(item, tuple) or len(item) != 2:
                continue
            name, value = item
            if not isinstance(name, bytes) or name.lower() != b"x-request-id":
                continue
            if not isinstance(value, bytes):
                continue
            try:
                candidate = value.decode("latin-1").strip()
            except Exception:
                candidate = ""
            if candidate and self._ALLOWED_REQUEST_ID.fullmatch(candidate):
                return candidate
        return ""


class RequestLoggingMiddleware:
    def __init__(
        self,
        app: Callable,
        *,
        log_request_start: bool = False,
        excluded_paths: set[str] | None = None,
    ) -> None:
        self.app = app
        self.log_request_start = log_request_start
        self.excluded_paths = excluded_paths or {
            "/_stackemic/health",
            "/_stackemic/ready",
            "/openapi.json",
        }

        self.stdlib_logger = logging.getLogger("stackemic.requests")

    async def __call__(
        self,
        scope: Dict[str, Any],
        receive: Callable,
        send: Callable,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = self._get_request_id(scope)
        logging_context = (
            structlog.contextvars.bound_contextvars(request_id=request_id)
            if STRUCTLOG_AVAILABLE
            else nullcontext()
        )

        with logging_context:
            path = scope.get("path", "")
            method = scope.get("method", "")
            start_time = time.perf_counter()
            status_code = 500
            should_log = path not in self.excluded_paths

            if should_log and self.log_request_start:
                self._log("info", "Request started", {"method": method, "path": path})

            async def send_with_request_id(message: Dict[str, Any]) -> None:
                nonlocal status_code

                if message["type"] == "http.response.start":
                    status_code = message.get("status", 500)

                await send(message)

            try:
                await self.app(scope, receive, send_with_request_id)
            finally:
                if should_log:
                    duration_ms = (time.perf_counter() - start_time) * 1000
                    scope_state = self._scope_state(scope)
                    fields = self.build_log_fields(
                        request_id=request_id,
                        method=method,
                        path=path,
                        route_id=str(scope_state.get("route_id", "")),
                        route_owner=str(scope_state.get("route_owner", "")),
                        route_method=str(scope_state.get("route_method", "")),
                        status_code=status_code,
                        duration_ms=round(duration_ms, 2),
                        failure_code=scope_state.get("failure_code"),
                        exception_type=scope_state.get("exception_type"),
                        exception_message=scope_state.get("exception_message"),
                    )
                    asgi_state = getattr(scope.get("app"), "state", None)
                    instance = getattr(asgi_state, "stackemic_instance", None)
                    instrumentor = getattr(instance, "_telemetry_instrumentor", None)
                    record_result = getattr(instrumentor, "record_http_result", None)
                    if callable(record_result):
                        record_result(
                            status_code=status_code,
                            http_method=method,
                            endpoint=str(scope_state.get("route_id", "") or path),
                        )
                    if status_code >= 500:
                        self._log("error", "Request completed", fields)
                    elif status_code >= 400:
                        self._log("warning", "Request completed", fields)
                    else:
                        self._log("info", "Request completed", fields)

    def _get_request_id(self, scope: Dict[str, Any]) -> str:
        scope_state = scope.get("state")
        if isinstance(scope_state, dict):
            candidate = scope_state.get("request_id")
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        candidate = _request_id.get()
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
        return ""

    @staticmethod
    def build_log_fields(
        *,
        request_id: str,
        method: str,
        path: str,
        route_id: str,
        route_owner: str,
        route_method: str,
        status_code: int,
        duration_ms: float,
        failure_code: str | None = None,
        exception_type: str | None = None,
        exception_message: str | None = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "request_id": request_id,
            "method": method,
            "path": path,
            "route_id": route_id,
            "route_owner": route_owner,
            "route_method": route_method,
            "status_code": status_code,
            "duration_ms": duration_ms,
            "failure_code": (
                failure_code.strip()
                if isinstance(failure_code, str) and failure_code.strip()
                else None
            ),
        }
        if isinstance(exception_type, str) and exception_type.strip():
            payload["exception_type"] = exception_type.strip()
        if isinstance(exception_message, str) and exception_message.strip():
            payload["exception_message"] = exception_message.strip()
        return payload

    @staticmethod
    def _scope_state(scope: Dict[str, Any]) -> Dict[str, Any]:
        scope_state = scope.get("state")
        if isinstance(scope_state, dict):
            return scope_state
        return {}

    def _log(self, level: str, message: str, fields: Dict[str, Any]) -> None:
        # structlog prints to stdout until it is configured, which would bypass the
        # logging handlers, levels, and redaction of the application. Use it only
        # after configure_logging() or the application configured it.
        if STRUCTLOG_AVAILABLE and structlog.is_configured():
            getattr(structlog.get_logger("stackemic.requests"), level)(message, **fields)
            return
        getattr(self.stdlib_logger, level)(message, extra=fields)


__all__ = [
    "STRUCTLOG_AVAILABLE",
    "RequestIdMiddleware",
    "RequestLoggingMiddleware",
    "configure_logging",
    "get_request_id",
    "set_request_debug_errors",
    "set_request_exception_details",
    "set_request_failure_code",
    "get_request_failure_code",
    "build_error_event",
    "log_error_event",
]
