"""Transport-neutral HTTP input and execution-request adaptation."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, MutableMapping, Sequence
from urllib.parse import quote

from ...core.contracts.config import RouteSpec
from ...core.contracts.download import DownloadFile
from ...core.errors import ValidationError
from ...core.execution.contracts import ExecutionRequest, TransportInputError
from ...transport.endpoint import allows_request_body, merge_request_inputs
from .routes import record_route_state


@dataclass(frozen=True)
class HTTPTransportInput:
    transport_request: Any
    headers: Mapping[str, str]
    path_params: Mapping[str, Any]
    query_items: tuple[tuple[str, Any], ...]
    body: bytes = b""
    form: Mapping[str, Any] | None = None


_MEDIA_TOKEN = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")


def _headers_for(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    headers = getattr(value, "headers", {})
    return headers if isinstance(headers, Mapping) else {}


def _header_value(headers: Mapping[str, Any], name: str) -> Any:
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return value
    return None


def _media_type(value: Any) -> str:
    raw = _header_value(_headers_for(value), "content-type")
    if raw is None:
        return ""
    media_type = str(raw).split(";", 1)[0].strip().lower()
    type_name, separator, subtype = media_type.partition("/")
    if (
        separator != "/"
        or "/" in subtype
        or "*" in type_name
        or "*" in subtype
        or _MEDIA_TOKEN.fullmatch(type_name) is None
        or _MEDIA_TOKEN.fullmatch(subtype) is None
    ):
        return ""
    return media_type


def has_json_content_type(request: Any) -> bool:
    media_type = _media_type(request)
    if media_type == "application/json":
        return True
    type_name, separator, subtype = media_type.partition("/")
    return (
        separator == "/"
        and type_name == "application"
        and subtype.endswith("+json")
        and subtype != "+json"
    )


def _coerce_json_body(raw_body: bytes, route_spec: RouteSpec, request: Any) -> dict[str, Any]:
    if not raw_body.strip() or not has_json_content_type(request):
        return {}
    try:
        parsed = json.loads(raw_body)
    except Exception as exc:
        raise TransportInputError(
            422, "invalid_json", "Malformed JSON body. Send a valid JSON object."
        ) from exc
    if isinstance(parsed, dict):
        return {str(key): value for key, value in parsed.items()}
    raise TransportInputError(422, "invalid_body_shape", "Expected a JSON object as request body.")


def _query_dict(query_items: tuple[tuple[str, Any], ...]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in query_items:
        name = str(key)
        if name in result:
            existing = result[name]
            if isinstance(existing, list):
                existing.append(value)
            else:
                result[name] = [existing, value]
        else:
            result[name] = value
    return result


def build_http_execution_request(
    input: HTTPTransportInput,
    route_spec: RouteSpec,
    ctx: Any,
) -> ExecutionRequest:
    """Build one execution request from transport-normalized HTTP input."""
    method = str(getattr(route_spec, "http_method", "") or "").upper()
    path_params = dict(input.path_params)
    query_dict = _query_dict(input.query_items)
    body_bytes = bytes(input.body or b"")

    if input.form is not None:
        if not allows_request_body(method) and input.form:
            raise TransportInputError(
                422,
                "body_not_allowed",
                "Request body not allowed for this method.",
            )
        body_dict = dict(input.form)
    elif allows_request_body(method):
        if body_bytes and not has_json_content_type(input):
            raise TransportInputError(
                415,
                "unsupported_media_type",
                "Request body media type is not supported. Send Content-Type: application/json.",
            )
        body_dict = _coerce_json_body(body_bytes, route_spec, input)
    else:
        if body_bytes:
            raise TransportInputError(
                422,
                "body_not_allowed",
                "Request body not allowed for this method.",
            )
        body_dict = {}

    # Field-level input errors reach the executor, which reports them only after
    # the identity policies admit the caller.
    input_error: ValidationError | None = None
    try:
        payload = merge_request_inputs(body_dict, query_dict, path_params, route_spec)
    except ValidationError as exc:
        payload, input_error = {}, exc
    headers = {str(key): str(value) for key, value in input.headers.items()}
    record_route_state(input.transport_request, route_spec)
    return ExecutionRequest(
        route_spec=route_spec,
        payload=payload,
        transport_request=input.transport_request,
        headers=headers,
        request_id=str(_header_value(input.headers, "x-request-id") or "").strip() or None,
        path_params=path_params,
        query_params=query_dict,
        body=body_bytes,
        state={
            "stack_name": getattr(ctx, "app_name", None),
            "route_id": route_spec.id,
            "route_owner": route_spec.owner,
            "route_method": route_spec.method_name,
        },
        input_error=input_error,
    )


def content_disposition(file: DownloadFile) -> str:
    """Return the ``Content-Disposition`` header value for a file response.

    ASCII names use a quoted ``filename`` parameter. Other names use the RFC
    6266 ``filename*`` parameter with UTF-8 percent-encoding.
    """
    disposition = "inline" if file.inline else "attachment"
    encoded = quote(file.filename)
    if encoded == file.filename:
        return f'{disposition}; filename="{file.filename}"'
    return f"{disposition}; filename*=utf-8''{encoded}"


_BYTE_RANGE = re.compile(r"^\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class ByteRangeParts:
    """Status, body, and range headers of an in-memory file answer."""

    status: int
    body: bytes
    headers: Mapping[str, str]


def _single_byte_range(header: str, size: int) -> tuple[int, int] | None | bool:
    match = _BYTE_RANGE.match(header)
    if match is None:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if not first:
        length = int(last)
        if length == 0 or size == 0:
            return False
        return max(0, size - length), size - 1
    start = int(first)
    if last and int(last) < start:
        return None
    if start >= size:
        return False
    end = int(last) if last else size - 1
    return start, min(end, size - 1)


def byte_range_parts(content: bytes, range_header: str | None) -> ByteRangeParts:
    """Answer one byte range of an in-memory file body, as RFC 9110 section 14 describes.

    One satisfiable range gives ``206`` with ``Content-Range``. A range that starts past the
    end gives ``416`` with ``Content-Range: bytes */<size>``. No header, several ranges,
    another unit, or a malformed range gives the whole body with ``200``. Every answer
    has ``Accept-Ranges: bytes``.
    """

    size = len(content)
    headers = {"accept-ranges": "bytes"}
    selected = _single_byte_range(range_header, size) if range_header else None
    if selected is False:
        return ByteRangeParts(416, b"", {**headers, "content-range": f"bytes */{size}"})
    if isinstance(selected, tuple):
        start, end = selected
        return ByteRangeParts(
            206,
            content[start : end + 1],
            {**headers, "content-range": f"bytes {start}-{end}/{size}"},
        )
    return ByteRangeParts(200, content, headers)


async def send_bytes_file(
    scope: MutableMapping[str, Any],
    send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    *,
    content: bytes,
    raw_headers: Sequence[tuple[bytes, bytes]],
) -> None:
    """Send an in-memory ``200`` file body over ASGI, with one byte range and HEAD.

    ``raw_headers`` are the headers of the whole answer. A HEAD request gets the headers
    of the answer and no body.
    """

    range_header = None
    for name, value in scope.get("headers", ()):
        if name.lower() == b"range":
            range_header = value.decode("latin-1")
            break
    parts = byte_range_parts(content, range_header)
    headers = [
        (name, value)
        for name, value in raw_headers
        if name.lower() not in {b"content-length", b"accept-ranges", b"content-range"}
    ]
    headers.extend(
        (name.encode("latin-1"), value.encode("latin-1")) for name, value in parts.headers.items()
    )
    headers.append((b"content-length", str(len(parts.body)).encode("latin-1")))
    head = str(scope.get("method", "GET")).upper() == "HEAD"
    await send({"type": "http.response.start", "status": parts.status, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if head else parts.body})


__all__ = [
    "ByteRangeParts",
    "byte_range_parts",
    "send_bytes_file",
    "content_disposition",
    "HTTPTransportInput",
    "build_http_execution_request",
    "has_json_content_type",
]
