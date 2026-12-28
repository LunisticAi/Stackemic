"""Call a Stackemic application over HTTP with the methods of its stacks.

The client maps each method to its route in the configuration graph. It adds retries, a
startup wait, request and response interceptors, and typed exceptions.
"""

from __future__ import annotations

import random
import re
import time
import weakref
from collections.abc import Callable, Mapping
from typing import Any, Dict, Optional, Protocol, cast
from urllib.parse import quote

from pydantic import TypeAdapter

from stackemic.transport.endpoint import (
    build_transport_contract,
    query_schema_uses_json_encoding,
)

from .exceptions import (
    RUNTIME_NOT_READY,
    RUNTIME_STARTUP_FAILED,
    StackemicHttpError,
    StackemicNetworkError,
    StackemicStartupFailedError,
    StackemicStartupTimeoutError,
    StackemicTimeoutError,
)
from .options import (
    ErrorContext,
    RequestContext,
    ResponseContext,
    StackemicClientOptions,
)


class _HttpCaller:
    """Low-level HTTP caller with retry logic and interceptors."""

    def __init__(
        self,
        httpx_client: "_HttpClientLike",
        method_map: Dict[str, Dict[str, Any]],
        base_url: str,
        options: StackemicClientOptions,
    ) -> None:
        self._client = httpx_client
        self._map = method_map
        self._base = base_url.rstrip("/")
        self._options = options

    def _calculate_backoff(self, attempt: int) -> float:
        """Calculate delay with exponential backoff and jitter."""
        # Exponential: base_delay * 2^attempt
        delay = self._options.base_delay * (2**attempt)
        # Cap at max_delay
        delay = min(delay, self._options.max_delay)
        # Add jitter: ±25%
        jitter = delay * 0.25 * (2 * random.random() - 1)
        return cast(float, max(0, delay + jitter))

    def _should_retry(
        self,
        method: str,
        status: int,
        attempt: int,
        headers: Mapping[str, Any] | None = None,
    ) -> bool:
        """Determine if request should be retried."""
        # Check attempt limit
        if attempt >= self._options.retry_attempts:
            return False
        # Check if status is retryable
        if status != 0 and status not in self._options.retry_statuses:
            return False
        # Check if method is retryable
        normalized_method = method.upper()
        if self._options.retry_methods is not None:
            retry_methods = {value.upper() for value in self._options.retry_methods}
            if normalized_method not in retry_methods:
                return False
        return self._may_repeat(normalized_method, headers)

    def _may_repeat(self, method: str, headers: Mapping[str, Any] | None) -> bool:
        """True when sending the request twice cannot run it twice."""
        if method.upper() not in {"POST", "PATCH"}:
            return True
        if (
            not self._options.server_idempotency_supported
            or self._options.idempotency_key_factory is None
        ):
            return False
        idempotency_key = next(
            (
                value
                for name, value in (headers or {}).items()
                if str(name).lower() == "idempotency-key"
            ),
            None,
        )
        return bool(str(idempotency_key or "").strip())

    @staticmethod
    def _connection_refused(error: BaseException) -> bool:
        """True when the connection was never made, so the request was not sent."""
        current: BaseException | None = error
        for _depth in range(5):
            if current is None:
                return False
            if isinstance(current, ConnectionRefusedError) or any(
                cls.__name__ == "ConnectError" for cls in type(current).__mro__
            ):
                return True
            current = current.__cause__ or current.__context__
        return False

    @staticmethod
    def _network_failure(error: BaseException) -> bool:
        """True for a transport failure; any other error is not evidence that the
        runtime is starting."""
        return isinstance(error, OSError) or any(
            cls.__name__ == "TransportError" for cls in type(error).__mro__
        )

    @staticmethod
    def _retry_after(response: "_ResponseLike") -> float | None:
        value = response.headers.get("retry-after") or response.headers.get("Retry-After")
        text = str(value or "").strip()
        return float(text) if text.isdigit() else None

    def _send(
        self,
        method: str,
        url: str,
        endpoint_id: str,
        attempt: int,
        **kwargs: object,
    ) -> "_ResponseLike":
        """Send a single request with timeout handling."""
        try:
            kwargs["timeout"] = self._options.timeout
            response = self._client.request(method, url, **kwargs)
            return response
        except Exception as e:
            # Check for timeout
            error_name = type(e).__name__.lower()
            if "timeout" in error_name or "timedout" in error_name:
                raise StackemicTimeoutError(
                    timeout=self._options.timeout,
                    url=url,
                    method=method,
                    endpoint_id=endpoint_id,
                    attempt=attempt,
                )
            # Network error
            raise StackemicNetworkError(
                cause=e,
                url=url,
                method=method,
                endpoint_id=endpoint_id,
                attempt=attempt,
            )

    def _call_endpoint(self, endpoint_id: str, **kwargs: object) -> Any:
        """Execute request with retry loop and interceptors."""
        meta = self._map.get(endpoint_id)
        if not meta:
            raise AttributeError(f"No HTTP mapping for method '{endpoint_id}'")

        method = meta.get("http_method", "GET").upper()
        path = str(meta["path"])
        body = dict(kwargs)
        for parameter in re.findall(r"\{([^{}]+)\}", path):
            if parameter not in body:
                raise TypeError(f"Missing path parameter '{parameter}' for method '{endpoint_id}'")
            path = path.replace(
                f"{{{parameter}}}",
                quote(str(body.pop(parameter)), safe=""),
            )
        url = f"{self._base}{path}"

        attempt = 0
        idempotency_key: str | None = None
        if method in {"POST", "PATCH"} and self._options.idempotency_key_factory:
            initial_context = RequestContext(
                method=method,
                url=url,
                endpoint_id=endpoint_id,
                attempt=0,
                headers=dict(self._options.default_headers),
                body=body,
            )
            generated_key = self._options.idempotency_key_factory(initial_context)
            if str(generated_key).strip():
                idempotency_key = str(generated_key).strip()

        startup_timeout = self._options.startup_timeout
        startup_deadline: float | None = None
        startup_waits = 0

        def wait_for_runtime(
            request: RequestContext, delay: float | None, cause: Exception
        ) -> None:
            """Wait before the request is sent again; each call follows an outcome
            that proves the request did not run."""
            nonlocal startup_deadline, startup_waits
            assert startup_timeout is not None
            now = time.monotonic()
            if startup_deadline is None:
                startup_deadline = now + startup_timeout
            remaining = startup_deadline - now
            if remaining <= 0:
                timeout_error = StackemicStartupTimeoutError(
                    timeout=startup_timeout,
                    url=url,
                    method=method,
                    endpoint_id=endpoint_id,
                    cause=cause,
                )
                if self._options.on_error:
                    self._options.on_error(
                        ErrorContext(request=request, error=timeout_error, will_retry=False)
                    )
                raise timeout_error from cause
            pause = delay if delay is not None else min(1.0, 0.25 * (2**startup_waits))
            startup_waits += 1
            time.sleep(min(pause, remaining))

        while True:
            # Build request context
            ctx = RequestContext(
                method=method,
                url=url,
                endpoint_id=endpoint_id,
                attempt=attempt,
                headers=dict(self._options.default_headers),
                body=body,
            )
            if idempotency_key is not None:
                ctx.headers["Idempotency-Key"] = idempotency_key

            # Before request interceptor
            if self._options.before_request:
                modified = self._options.before_request(ctx)
                if modified is not None:
                    ctx = modified
            if idempotency_key is not None:
                for header_name in tuple(ctx.headers):
                    if str(header_name).lower() == "idempotency-key":
                        del ctx.headers[header_name]
                ctx.headers["Idempotency-Key"] = idempotency_key

            start_time = time.monotonic()
            if method in ("GET", "DELETE", "HEAD", "OPTIONS"):
                if self._options.allow_body_on_get and ctx.body is not None:
                    request_kwargs = {"json": ctx.body}
                else:
                    query = dict(ctx.body or {})
                    for name, annotation in meta.get("json_query_annotations", {}).items():
                        if name not in query or query[name] is None:
                            continue
                        query[name] = TypeAdapter(annotation).dump_json(query[name]).decode("utf-8")
                    request_kwargs = {"params": query}
            else:
                request_kwargs = {"json": ctx.body}

            try:
                response = self._send(
                    method,
                    url,
                    endpoint_id,
                    attempt,
                    headers=ctx.headers,
                    **request_kwargs,
                )
                elapsed_ms = (time.monotonic() - start_time) * 1000

                # Check for HTTP errors
                if response.status_code >= 400:
                    will_retry = self._should_retry(
                        method,
                        response.status_code,
                        attempt,
                        ctx.headers,
                    )

                    error = StackemicHttpError(
                        status=response.status_code,
                        url=url,
                        method=method,
                        endpoint_id=endpoint_id,
                        body=self._safe_json(response),
                        attempt=attempt,
                        headers=dict(response.headers),
                    )
                    startup_code = (
                        error.code
                        if startup_timeout is not None and response.status_code == 503
                        else None
                    )
                    if startup_code == RUNTIME_STARTUP_FAILED:
                        failed = StackemicStartupFailedError(
                            status=error.status,
                            url=error.url,
                            method=error.method,
                            endpoint_id=error.endpoint_id,
                            body=error.body,
                            attempt=error.attempt,
                            headers=error.headers,
                        )
                        if self._options.on_error:
                            self._options.on_error(
                                ErrorContext(request=ctx, error=failed, will_retry=False)
                            )
                        raise failed
                    if startup_code == RUNTIME_NOT_READY:
                        wait_for_runtime(ctx, self._retry_after(response), error)
                        continue

                    # On error interceptor
                    if self._options.on_error:
                        self._options.on_error(
                            ErrorContext(
                                request=ctx,
                                error=error,
                                will_retry=will_retry,
                            )
                        )

                    if will_retry:
                        delay = self._calculate_backoff(attempt)
                        time.sleep(delay)
                        attempt += 1
                        continue

                    raise error

                # Success - parse response
                body = self._parse_response(response)

                # After response interceptor
                if self._options.after_response:
                    self._options.after_response(
                        ResponseContext(
                            request=ctx,
                            status=response.status_code,
                            headers=dict(response.headers),
                            body=body,
                            elapsed_ms=elapsed_ms,
                        )
                    )

                return body

            except (StackemicTimeoutError, StackemicNetworkError) as e:
                if (
                    startup_timeout is not None
                    and isinstance(e, StackemicNetworkError)
                    and (
                        self._connection_refused(e.cause)
                        or (
                            self._network_failure(e.cause) and self._may_repeat(method, ctx.headers)
                        )
                    )
                ):
                    wait_for_runtime(ctx, None, e)
                    continue
                will_retry = self._should_retry(method, 0, attempt, ctx.headers)

                # On error interceptor
                if self._options.on_error:
                    self._options.on_error(
                        ErrorContext(
                            request=ctx,
                            error=e,
                            will_retry=will_retry,
                        )
                    )

                if will_retry:
                    delay = self._calculate_backoff(attempt)
                    time.sleep(delay)
                    attempt += 1
                    continue

                raise

    def _safe_json(self, response: "_ResponseLike") -> Any:
        """Safely extract JSON from response, returning None on failure."""
        try:
            return response.json()
        except Exception:
            return None

    def _parse_response(self, response: "_ResponseLike") -> Any:
        """Parse response body based on content type."""
        # Handle 204 No Content
        if response.status_code == 204:
            return None

        # Handle empty body
        content = response.content
        if not content:
            return None

        # Try JSON first
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                return response.json()
            except Exception:
                return response.text

        # Return text for other content types
        return response.text

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name not in self._map:
            raise AttributeError(f"No HTTP mapping for method '{name}'")

        def caller(**kwargs: object) -> Any:
            return self._call_endpoint(name, **kwargs)

        return caller


class _HttpNamespace:
    def __init__(self, caller: _HttpCaller, routes: Mapping[str, str]):
        self._caller = caller
        self._routes = dict(routes)

    def __getattr__(self, name: str) -> Callable[..., Any]:
        route_id = self._routes.get(name)
        if route_id is None:
            raise AttributeError(f"No HTTP mapping for method '{name}'")
        return cast(Callable[..., Any], getattr(self._caller, route_id))


def _owner_namespace(owner: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", owner).lower()


def over_http(
    stack_factory: Callable[..., Any],
    *models: type[Any],
    base_url: str = "",
    options: Optional[StackemicClientOptions] = None,
    auth: Optional[Any] = None,
    headers: Optional[Dict[str, str]] = None,
    transport: Optional[Any] = None,
) -> Any:
    """Create an HTTP client proxy that mirrors the Stack endpoint hierarchy.

    Args:
        stack_factory: The Stack factory function.
        *models: Model classes to include in the client.
        base_url: Base URL for requests (e.g., "http://localhost:8000/api").
            Can also be set via options.base_url.
        options: Client configuration options (timeout, retry, interceptors).
        auth: Authentication handler passed to httpx.Client.
        headers: Default headers passed to httpx.Client.
        transport: Custom httpx transport (e.g., httpx.ASGITransport for testing).

    Returns:
        A facade object with methods for each HTTP endpoint.

    Example:
        >>> from stackemic.client import over_http
        >>> from stackemic.client import StackemicClientOptions
        >>>
        >>> options = StackemicClientOptions(
        ...     retry_attempts=3,
        ...     timeout=10.0,
        ...     before_request=lambda ctx: print(f"Calling {ctx.endpoint_id}"),
        ... )
        >>> client = over_http(Stack, User, base_url="http://localhost:8000/api", options=options)
        >>> client.get(id=1)
    """
    try:
        import httpx  # type: ignore
    except Exception as e:  # pragma: no cover
        raise RuntimeError(
            "httpx is required for over_http(). Install stackemic[http] or add httpx."
        ) from e

    # Resolve options
    if options is None:
        options = StackemicClientOptions()

    # Resolve base_url (explicit param takes precedence)
    resolved_base_url = base_url or options.base_url
    if not resolved_base_url:
        raise ValueError("base_url must be provided either directly or via options")

    # Merge headers
    merged_headers = dict(options.default_headers)
    if headers:
        merged_headers.update(headers)

    # Build Stack class and consume its one authoritative route graph.
    StackClass = stack_factory(*models)
    config = StackClass.get_config()
    routes = tuple(config.iter_routes())
    method_map: Dict[str, Dict[str, Any]] = {}
    routes_by_method: dict[str, list[Any]] = {}
    routes_by_owner: dict[str, dict[str, str]] = {}
    for route in routes:
        transport_contract = build_transport_contract(route)
        method_map[route.id] = {
            "http_method": route.http_method.upper(),
            "path": route.path,
            "json_query_annotations": {
                parameter.name: parameter.annotation
                for parameter in transport_contract.at("query")
                if query_schema_uses_json_encoding(
                    parameter.schema,
                    annotation=parameter.annotation,
                )
            },
        }
        routes_by_method.setdefault(route.method_name, []).append(route)
        owner_routes = routes_by_owner.setdefault(route.owner, {})
        if route.method_name in owner_routes:
            raise ValueError(f"Duplicate client route name '{route.owner}.{route.method_name}'")
        owner_routes[route.method_name] = route.id

    # Create httpx client. A transport that the caller made stays open: the caller closes it.
    owns_connections = transport is None
    if (
        transport is not None
        and hasattr(transport, "request")
        and not hasattr(transport, "handle_request")
    ):
        client = transport
    else:
        # If an async-only ASGI transport is provided, wrap it for sync Client usage.
        if (
            transport is not None
            and hasattr(transport, "handle_async_request")
            and not hasattr(transport, "handle_request")
        ):

            class _SyncASGITransport(httpx.BaseTransport):  # type: ignore
                def __init__(self, inner: Any) -> None:
                    self._inner = inner

                def handle_request(self, request: Any) -> Any:
                    import anyio

                    return anyio.run(self._inner.handle_async_request, request)

            transport = _SyncASGITransport(transport)
        client = httpx.Client(
            base_url=resolved_base_url,
            auth=auth,
            headers=merged_headers,
            transport=transport,
        )

    caller = _HttpCaller(client, method_map, resolved_base_url, options)
    if owns_connections:
        # Each method of the client keeps the caller, so this runs after the last one is gone.
        weakref.finalize(caller, client.close)

    # Hierarchical facade object
    class HttpStackFacade:
        pass

    facade = HttpStackFacade()

    for method_name, method_routes in routes_by_method.items():
        if len(method_routes) == 1:
            setattr(facade, method_name, getattr(caller, method_routes[0].id))

    for owner, owner_routes in routes_by_owner.items():
        setattr(facade, _owner_namespace(owner), _HttpNamespace(caller, owner_routes))

    return facade


class _ResponseLike(Protocol):
    status_code: int
    headers: Mapping[str, str]
    content: bytes
    text: str

    def json(self) -> Any: ...


class _HttpClientLike(Protocol):
    def request(self, method: str, url: str, **kwargs: object) -> _ResponseLike: ...
