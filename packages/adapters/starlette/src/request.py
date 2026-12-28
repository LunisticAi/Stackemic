"""Starlette request transport adaptation."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from typing import Any, Dict, cast

from python_multipart.multipart import parse_options_header
from stackemic.adapters.sdk.http import (
    HTTPTransportInput,
    build_http_execution_request,
)
from stackemic.adapters.sdk.uploads import close_after_response
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.execution.contracts import TransportInputError
from stackemic.storage import UploadFile
from stackemic.storage.upload import accepts_upload, accepts_upload_list
from stackemic.transport.endpoint import allows_request_body, resolve_max_body_bytes
from starlette.formparsers import MultiPartException, MultiPartParser


class _MultipartBodyTooLarge(MultiPartException):
    pass


_MEDIA_TOKEN = r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$"


def _read_query_items(request: Any) -> tuple[tuple[str, Any], ...]:
    query_params: Any = getattr(request, "query_params", {})
    try:
        return tuple((str(key), value) for key, value in query_params.multi_items())
    except Exception:
        try:
            return tuple((str(key), value) for key, value in dict(query_params).items())
        except Exception:
            return ()


def _media_type(request: Any) -> str:
    raw = str(getattr(request, "headers", {}).get("content-type", "")).strip()
    if not raw:
        return ""
    media_type, _options = parse_options_header(raw)
    normalized: str = media_type.decode("latin-1").lower()
    type_name, separator, subtype = normalized.partition("/")
    if (
        separator != "/"
        or "/" in subtype
        or "*" in type_name
        or "*" in subtype
        or re.fullmatch(_MEDIA_TOKEN, type_name) is None
        or re.fullmatch(_MEDIA_TOKEN, subtype) is None
    ):
        return ""
    return normalized


def _content_length(request: Any) -> int | None:
    value = getattr(request, "headers", {}).get("content-length")
    if value is None:
        return None
    try:
        return int(str(value))
    except (TypeError, ValueError) as exc:
        raise TransportInputError(
            400,
            "invalid_content_length",
            "Invalid Content-Length.",
        ) from exc


async def read_body_capped(request: Any, max_bytes: int) -> bytes:
    content_length = _content_length(request)
    if content_length is not None and content_length > max_bytes:
        raise TransportInputError(413, "payload_too_large", "Request body exceeds maximum size.")
    total = 0
    chunks = bytearray()
    try:
        stream = request.stream()
        async for chunk in stream:
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise TransportInputError(
                    413,
                    "payload_too_large",
                    "Request body exceeds maximum size.",
                )
            chunks.extend(chunk)
        return bytes(chunks)
    except TypeError:
        body_reader = getattr(request, "body", None)
        raw_obj = await body_reader() if callable(body_reader) else b""
        raw = bytes(raw_obj) if isinstance(raw_obj, (bytes, bytearray, memoryview)) else b""
        if len(raw) > max_bytes:
            raise TransportInputError(
                413,
                "payload_too_large",
                "Request body exceeds maximum size.",
            )
        return raw


async def _multipart_stream_capped(
    request: Any,
    max_body_bytes: int,
) -> AsyncGenerator[bytes, None]:
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_body_bytes:
            raise _MultipartBodyTooLarge("Request body exceeds maximum size.")
        yield chunk


async def _parse_multipart_form(
    request: Any,
    route_spec: RouteSpec,
    max_body_bytes: int,
) -> Dict[str, Any]:
    content_length = _content_length(request)
    if content_length is not None and content_length > max_body_bytes:
        raise TransportInputError(413, "payload_too_large", "Request body exceeds maximum size.")
    try:
        form = await MultiPartParser(
            headers=request.headers,
            stream=_multipart_stream_capped(request, max_body_bytes),
        ).parse()
    except _MultipartBodyTooLarge as exc:
        raise TransportInputError(
            413,
            "payload_too_large",
            "Request body exceeds maximum size.",
        ) from exc
    except Exception as exc:
        raise TransportInputError(422, "invalid_form_data", "Malformed form data.") from exc
    setattr(request, "_form", form)
    close_after_response(request, form)
    try:
        type_params = dict(getattr(route_spec.type_info, "parameters", {}) or {})
    except (TypeError, ValueError, AttributeError):
        type_params = {}
    result: Dict[str, Any] = {}
    for key in form:
        processed: list[Any] = []
        for item in form.getlist(key):
            if hasattr(item, "filename") and accepts_upload(type_params.get(key)):
                upload_item = cast(Any, item)
                processed.append(
                    UploadFile(
                        filename=upload_item.filename or "unknown",
                        content_type=upload_item.content_type or "application/octet-stream",
                        file=upload_item.file,
                        size=getattr(upload_item, "size", None),
                        headers=dict(getattr(upload_item, "headers", {})),
                    )
                )
            else:
                processed.append(item)
        if len(processed) == 1 and not accepts_upload_list(type_params.get(key)):
            result[key] = processed[0]
        elif processed:
            result[key] = processed
    return result


async def adapt_request(
    request: Any,
    route_spec: RouteSpec,
    ctx: Any,
) -> Any:
    max_body_bytes = resolve_max_body_bytes(route_spec, ctx.default_max_body_bytes)
    method = str(getattr(route_spec, "http_method", "")).upper()
    path_params = dict(getattr(request, "path_params", {}) or {})
    headers = {
        str(key): str(value) for key, value in dict(getattr(request, "headers", {}) or {}).items()
    }
    body = b""
    form: Dict[str, Any] | None = None
    if allows_request_body(method) and _media_type(request) == "multipart/form-data":
        form = await _parse_multipart_form(request, route_spec, max_body_bytes)
    else:
        body = await read_body_capped(request, max_body_bytes)
    return build_http_execution_request(
        HTTPTransportInput(
            transport_request=request,
            headers=headers,
            path_params=path_params,
            query_items=_read_query_items(request),
            body=body,
            form=form,
        ),
        route_spec,
        ctx,
    )


__all__ = ["adapt_request", "read_body_capped"]
