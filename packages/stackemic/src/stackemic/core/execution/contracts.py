"""Transport execution contracts shared by adapters and runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Mapping, Protocol

from stackemic.core.contracts.download import DownloadFile
from stackemic.core.errors import StackemicError
from stackemic.core.errors.contracts import (
    DatabaseErrorMapper,
    ErrorMapper,
    NormalizedErrorMappings,
)

if TYPE_CHECKING:
    from stackemic.core.contracts.config import RouteSpec


@dataclass(frozen=True)
class ExecutionRequest:
    route_spec: "RouteSpec"
    payload: Mapping[str, Any]
    transport_request: Any | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    request_id: str | None = None
    path_params: Mapping[str, Any] = field(default_factory=dict)
    query_params: Mapping[str, Any] = field(default_factory=dict)
    body: Any | None = None
    ctx: Mapping[str, Any] = field(default_factory=dict)
    plugins: Mapping[str, Any] = field(default_factory=dict)
    state: Mapping[str, Any] = field(default_factory=dict)
    policy_overrides: Mapping[str, Any] = field(default_factory=dict)
    # Input the adapter already rejected. The executor reports it only after the
    # identity policies admit the caller, like its own payload validation errors.
    input_error: StackemicError | None = None


class TransportInputError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str = "",
        headers: Mapping[str, str] | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.headers = dict(headers or {})
        self.details = dict(details or {})
        super().__init__(message)


@dataclass(frozen=True)
class ExecutionResult:
    status: int
    data: Any = None
    headers: Mapping[str, str] = field(default_factory=dict)
    error: StackemicError | None = None
    prepared_response: Any | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ExecutionStream:
    status: int
    chunks: AsyncIterator[Any]
    headers: Mapping[str, str] = field(default_factory=dict)


class ExecutionStreamError(Exception):
    """A route stream failed after readiness. Raised by ``ExecutionStream.chunks``.

    ``error`` is the error that a non-stream in-process call raises for the same
    failure. ``payload`` is the exact body of the HTTP SSE error frame.
    """

    def __init__(self, error: StackemicError, payload: dict[str, Any]) -> None:
        super().__init__(str(error))
        self.error = error
        self.payload = payload

    @property
    def status(self) -> int:
        return int(self.payload["detail"]["status"])

    @property
    def code(self) -> str:
        return str(self.payload["detail"]["code"])


@dataclass(frozen=True)
class ExecutionFile:
    """Successful result of a route that declares ``-> DownloadFile``.

    Adapters send ``file`` as the binary response body with its media type and
    ``Content-Disposition``. The transaction is complete when this result
    exists.
    """

    status: int
    file: DownloadFile
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class WebSocketCloseOutcome:
    """Transport-neutral close instruction returned by WebSocket execution."""

    code: int
    reason: str


@dataclass(frozen=True)
class RequestPreflightDecision:
    """Result of one request preflight before runtime activation and DB acquisition."""

    replay: ExecutionResult | None = None
    token: Any | None = field(default=None, repr=False, compare=False)


class RequestPreflight(Protocol):
    """Transport-neutral request deduplication or replay boundary.

    ``prepare`` receives the canonical JSON form of the validated request payload
    (``stackemic.core.execution.canonical.canonical_json_payload``): only mappings,
    lists, strings, finite numbers, booleans and None. Models include their default
    values, and sets are sorted, so equal requests give equal payloads.
    """

    name: str

    def matches(self, route_spec: "RouteSpec") -> bool: ...

    def prepare(
        self,
        request: ExecutionRequest,
        route_spec: "RouteSpec",
        payload: Mapping[str, Any],
        ownership: Any,
        config: Mapping[str, Any],
    ) -> RequestPreflightDecision | Any: ...

    def complete(
        self,
        token: Any,
        result: ExecutionResult,
        *,
        session: Any | None = None,
    ) -> Any: ...

    def abort(self, token: Any, error: BaseException | None = None) -> Any: ...


@dataclass(frozen=True)
class RuntimeBindings:
    session_dependency: Callable[[], Any] | None
    policy_engine: Any
    events_api: Any
    audit_api: Any
    handler_wrappers: tuple[Any, ...]
    error_mapper: ErrorMapper | None
    error_mappings: NormalizedErrorMappings = field(default_factory=dict)
    database_error_mapper: DatabaseErrorMapper | None = None
    request_timeout_seconds: float = 30.0
    shutdown_timeout_seconds: float = 5.0
    sync_worker_limit: int = 64
    backend_name: str = "unknown"
    response_preparer: Callable[[ExecutionResult], Any] | None = None
    application_id: str = "root"
    project_key: str = ""
    owner_app: Any | None = field(default=None, repr=False, compare=False)
    route_middlewares: tuple[tuple[type[Any], dict[str, Any]], ...] = ()
    route_exception_handlers: Mapping[type[Exception], Callable[..., Any]] = field(
        default_factory=dict
    )
    request_preflights: tuple[RequestPreflight, ...] = ()


__all__ = [
    "ExecutionRequest",
    "ExecutionResult",
    "ExecutionFile",
    "ExecutionStream",
    "ExecutionStreamError",
    "WebSocketCloseOutcome",
    "RuntimeBindings",
    "RequestPreflight",
    "RequestPreflightDecision",
    "TransportInputError",
]
