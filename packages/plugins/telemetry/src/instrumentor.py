from __future__ import annotations

import functools
import json
import logging
from contextlib import nullcontext
from typing import Any, Callable, Mapping

from stackemic.adapters.sdk import HandlerWrapper, HandlerWrapperContext
from stackemic.version import __version__

from .config import TelemetryConfig

try:
    from opentelemetry import metrics, trace  # type: ignore[import-not-found]
    from opentelemetry.trace import SpanKind, Status, StatusCode  # type: ignore[import-not-found]

    OTEL_AVAILABLE = True
except ImportError:
    OTEL_AVAILABLE = False
    metrics = None  # type: ignore
    trace = None  # type: ignore
    SpanKind = None  # type: ignore
    Status = None  # type: ignore
    StatusCode = None  # type: ignore

logger = logging.getLogger(__name__)


def _activation_attributes(
    handler_args: tuple[Any, ...], handler_kwargs: Mapping[str, Any]
) -> dict[str, tuple[str, ...]]:
    request = handler_kwargs.get("request")
    if request is None and handler_args:
        request = handler_args[0]
    state = getattr(request, "state", None)
    raw = getattr(state, "stackemic_activation_identities", ()) if state is not None else ()
    identities = _serialize_activation_identities(tuple(raw or ()))
    return {"activation.identity": identities} if identities else {}


def _serialize_activation_identities(raw: tuple[Any, ...]) -> tuple[str, ...]:
    identities = []
    for identity in raw:
        if isinstance(identity, str):
            identities.append(identity)
            continue
        if not isinstance(identity, Mapping):
            continue
        identities.append(
            json.dumps(
                {
                    name: str(identity.get(name) or "")
                    for name in (
                        "project_key",
                        "application_id",
                        "scope",
                        "scope_value",
                        "service",
                    )
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    return tuple(identities)


class Instrumentor:
    def __init__(
        self,
        tracer_provider: Any | None = None,
        meter_provider: Any | None = None,
        config: TelemetryConfig | None = None,
    ):
        if not OTEL_AVAILABLE:
            logger.warning("OpenTelemetry not available. Instrumentation will be skipped.")
        self._tracer_provider = tracer_provider
        self._meter_provider = meter_provider
        self._config = config or TelemetryConfig()
        self._tracer: Any | None = None
        self._meter: Any | None = None
        self._is_instrumented = False

    @property
    def tracer(self) -> Any | None:
        if not OTEL_AVAILABLE:
            return None
        if self._tracer is None:
            if self._tracer_provider:
                self._tracer = self._tracer_provider.get_tracer(
                    "stackemic", schema_url="https://opentelemetry.io/schemas/1.21.0"
                )
            else:
                self._tracer = trace.get_tracer(
                    "stackemic", schema_url="https://opentelemetry.io/schemas/1.21.0"
                )
        return self._tracer

    @property
    def meter(self) -> Any | None:
        if not OTEL_AVAILABLE:
            return None
        if self._meter is None:
            if self._meter_provider:
                self._meter = self._meter_provider.get_meter("stackemic", version=__version__)
            else:
                self._meter = metrics.get_meter("stackemic", version=__version__)
        return self._meter

    def instrument(self) -> None:
        if not OTEL_AVAILABLE:
            return
        if self._is_instrumented:
            return
        self._create_metrics()
        self._is_instrumented = True

    def uninstrument(self) -> None:
        self._is_instrumented = False

    def _create_metrics(self) -> None:
        if not self._config.metrics_enabled or self.meter is None:
            return
        self._request_counter = self.meter.create_counter(
            "stackemic.requests", unit="1", description="Number of requests processed"
        )
        self._request_duration = self.meter.create_histogram(
            "stackemic.request.duration", unit="s", description="Request duration in seconds"
        )
        self._active_requests = self.meter.create_up_down_counter(
            "stackemic.requests.active", unit="1", description="Number of active requests"
        )
        self._error_by_failure_code_counter = self.meter.create_counter(
            "stackemic.errors.by_failure_code",
            unit="1",
            description="Number of errors by failure code",
        )
        self._server_error_counter = self.meter.create_counter(
            "stackemic.server.errors",
            unit="1",
            description="Number of server-side request failures",
        )
        self._internal_surface_failure_counter = self.meter.create_counter(
            "stackemic.internal_surface.failures",
            unit="1",
            description="Number of internal surface failures",
        )
        self._readiness_failure_counter = self.meter.create_counter(
            "stackemic.readiness.failures", unit="1", description="Number of readiness failures"
        )
        self._readiness_check_counter = self.meter.create_counter(
            "stackemic.readiness.checks", unit="1", description="Number of readiness checks"
        )
        self._readiness_success_counter = self.meter.create_counter(
            "stackemic.readiness.successes",
            unit="1",
            description="Number of successful readiness checks",
        )
        self._embedding_texts_counter = self.meter.create_counter(
            "stackemic.embedding.texts", unit="1", description="Number of texts embedded"
        )
        self._embedding_tokens_counter = self.meter.create_counter(
            "stackemic.embedding.tokens",
            unit="1",
            description="Number of tokens embedded, when the provider reports them",
        )
        self._embedding_cache_hits_counter = self.meter.create_counter(
            "stackemic.embedding.cache_hits",
            unit="1",
            description="Number of embedding requests served from the cache",
        )
        self._embedding_cache_misses_counter = self.meter.create_counter(
            "stackemic.embedding.cache_misses",
            unit="1",
            description="Number of embedding requests that needed a provider call",
        )
        self._embedding_batch_duration = self.meter.create_histogram(
            "stackemic.embedding.batch_duration",
            unit="s",
            description="Duration of one embedding provider call in seconds",
        )

    def build_handler_wrapper(self) -> HandlerWrapper:
        def wrapper(
            handler: Callable[..., Any], context: HandlerWrapperContext
        ) -> Callable[..., Any]:
            return self._wrap_handler(handler, context)

        return wrapper

    def _wrap_handler(
        self, handler: Callable[..., Any], context: HandlerWrapperContext
    ) -> Callable[..., Any]:
        trace_enabled = self._config.should_trace_endpoint(context.route_path or "")
        tracer = self.tracer if trace_enabled else None
        metrics_enabled = self._config.metrics_enabled and any(
            hasattr(self, name)
            for name in ("_request_counter", "_request_duration", "_active_requests")
        )
        if tracer is None and not metrics_enabled:
            return handler
        endpoint_name = context.endpoint_name or getattr(handler, "__name__", "unknown")
        http_method = context.http_method or "UNKNOWN"
        application_id = str(context.application_id or "root")
        project_key = str(getattr(context, "project_key", "") or "")
        metric_attributes = {
            "http.method": http_method,
            "endpoint": endpoint_name,
            "application_id": application_id,
        }
        if project_key:
            metric_attributes["project_key"] = project_key

        @functools.wraps(handler)
        async def instrumented_handler(*handler_args: Any, **handler_kwargs: Any) -> Any:
            import time

            if metrics_enabled and hasattr(self, "_active_requests"):
                self._active_requests.add(1, metric_attributes)
            started = time.perf_counter()
            span_context = (
                tracer.start_as_current_span(
                    f"{http_method} {endpoint_name}",
                    kind=SpanKind.SERVER,
                )
                if tracer is not None
                else nullcontext(None)
            )
            with span_context as span:
                if span is not None:
                    span.set_attribute("http.method", http_method)
                    span.set_attribute("stackemic.endpoint", endpoint_name)
                    span.set_attribute("stackemic.route_id", context.route_id)
                    span.set_attribute("stackemic.route_path", context.route_path)
                    span.set_attribute("stackemic.application_id", application_id)
                    if project_key:
                        span.set_attribute("stackemic.project_key", project_key)
                try:
                    result = await handler(*handler_args, **handler_kwargs)
                    if span is not None:
                        span.set_status(Status(StatusCode.OK))
                    return result
                except Exception as e:
                    if span is not None:
                        span.set_status(Status(StatusCode.ERROR, str(e)))
                        span.record_exception(e)
                    if metrics_enabled:
                        activation_attributes = _activation_attributes(handler_args, handler_kwargs)
                        failure_code = str(getattr(e, "code", "") or "unhandled_exception")
                        self.record_error_by_failure_code(
                            failure_code,
                            http_method=http_method,
                            endpoint=endpoint_name,
                            application_id=application_id,
                            project_key=project_key,
                            activation_identity=tuple(
                                activation_attributes.get("activation.identity", ())
                            ),
                        )
                    raise
                finally:
                    final_attributes = {
                        **metric_attributes,
                        **_activation_attributes(handler_args, handler_kwargs),
                    }
                    activation_identity = final_attributes.get("activation.identity")
                    if span is not None and activation_identity:
                        span.set_attribute("stackemic.activation.identity", activation_identity)
                    duration = time.perf_counter() - started
                    if metrics_enabled and hasattr(self, "_request_counter"):
                        self._request_counter.add(1, final_attributes)
                    if metrics_enabled and hasattr(self, "_request_duration"):
                        self._request_duration.record(duration, final_attributes)
                    if metrics_enabled and hasattr(self, "_active_requests"):
                        self._active_requests.add(-1, metric_attributes)

        return instrumented_handler

    def record_error_by_failure_code(
        self,
        failure_code: str,
        *,
        http_method: str,
        endpoint: str,
        application_id: str = "root",
        project_key: str = "",
        activation_identity: tuple[Any, ...] = (),
    ) -> None:
        if hasattr(self, "_error_by_failure_code_counter"):
            attributes: dict[str, Any] = {
                "failure_code": str(failure_code or "unknown"),
                "http.method": str(http_method or "UNKNOWN"),
                "endpoint": str(endpoint or "unknown"),
                "application_id": str(application_id or "root"),
            }
            if project_key:
                attributes["project_key"] = str(project_key)
            if activation_identity:
                attributes["activation.identity"] = _serialize_activation_identities(
                    activation_identity
                )
            self._error_by_failure_code_counter.add(
                1,
                attributes,
            )

    def record_server_error(
        self,
        *,
        http_method: str,
        endpoint: str,
        application_id: str = "root",
        project_key: str = "",
    ) -> None:
        if hasattr(self, "_server_error_counter"):
            attributes = {
                "http.method": str(http_method or "UNKNOWN"),
                "endpoint": str(endpoint or "unknown"),
                "application_id": str(application_id or "root"),
            }
            if project_key:
                attributes["project_key"] = str(project_key)
            self._server_error_counter.add(
                1,
                attributes,
            )

    def record_http_result(
        self,
        *,
        status_code: int,
        http_method: str,
        endpoint: str,
        application_id: str = "root",
        project_key: str = "",
    ) -> None:
        if status_code >= 500:
            self.record_server_error(
                http_method=http_method,
                endpoint=endpoint,
                application_id=application_id,
                project_key=project_key,
            )

    def record_internal_surface_failure(self, failure_code: str) -> None:
        if hasattr(self, "_internal_surface_failure_counter"):
            self._internal_surface_failure_counter.add(
                1, {"failure_code": str(failure_code or "unknown")}
            )

    def record_readiness_failure(self, failure_code: str) -> None:
        if hasattr(self, "_readiness_failure_counter"):
            self._readiness_failure_counter.add(1, {"failure_code": str(failure_code or "unknown")})

    def record_readiness_result(self, ok: bool, code: str) -> None:
        if hasattr(self, "_readiness_check_counter"):
            self._readiness_check_counter.add(1)
        if ok:
            if hasattr(self, "_readiness_success_counter"):
                self._readiness_success_counter.add(1)
        else:
            self.record_readiness_failure(code)

    def record_embedding_batch(
        self,
        *,
        embedding: str,
        role: str,
        texts: int,
        tokens: int | None,
        seconds: float,
    ) -> None:
        attributes = {"embedding": embedding, "role": role}
        if hasattr(self, "_embedding_texts_counter"):
            self._embedding_texts_counter.add(texts, attributes)
        if tokens is not None and hasattr(self, "_embedding_tokens_counter"):
            self._embedding_tokens_counter.add(tokens, attributes)
        if hasattr(self, "_embedding_batch_duration"):
            self._embedding_batch_duration.record(seconds, attributes)

    def record_embedding_cache(self, *, embedding: str, role: str, hits: int, misses: int) -> None:
        attributes = {"embedding": embedding, "role": role}
        if hits and hasattr(self, "_embedding_cache_hits_counter"):
            self._embedding_cache_hits_counter.add(hits, attributes)
        if misses and hasattr(self, "_embedding_cache_misses_counter"):
            self._embedding_cache_misses_counter.add(misses, attributes)

    def is_instrumented(self) -> bool:
        return self._is_instrumented


__all__ = ["Instrumentor", "OTEL_AVAILABLE"]
