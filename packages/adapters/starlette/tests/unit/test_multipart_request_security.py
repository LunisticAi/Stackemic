from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest
import starlette.formparsers as starlette_formparsers
from stackemic.adapters.fastapi import request as fastapi_request
from stackemic.adapters.fastapi.request import adapt_request as fastapi_adapt_request
from stackemic.adapters.starlette import request as starlette_request
from stackemic.adapters.starlette.request import adapt_request as starlette_adapt_request
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.runtime.serve.execution.request import TransportInputError
from stackemic.storage import UploadFile
from starlette.requests import Request


@pytest.fixture(
    params=[starlette_adapt_request, fastapi_adapt_request], ids=["starlette", "fastapi"]
)
def adapt_request(request: pytest.FixtureRequest) -> Any:
    return request.param


class _ChunkedReceive:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = iter(chunks)
        self.calls = 0

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        try:
            chunk = next(self._chunks)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": True,
        }


def _multipart_body(payload: bytes = b"safe upload") -> tuple[bytes, str]:
    boundary = "stackemic-security-boundary"
    content_type = f"multipart/form-data; boundary={boundary}"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="payload.txt"\r\n'
        "Content-Type: text/plain\r\n"
        "\r\n"
    ).encode()
    body += payload
    body += f"\r\n--{boundary}--\r\n".encode()
    return body, content_type


def _request(
    *,
    method: str,
    chunks: list[bytes],
    content_type: str,
    content_length: int | None,
) -> tuple[Request, _ChunkedReceive]:
    headers = [(b"content-type", content_type.encode())]
    if content_length is None:
        headers.append((b"transfer-encoding", b"chunked"))
    else:
        headers.append((b"content-length", str(content_length).encode()))
    receive = _ChunkedReceive(chunks)
    request = Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": "/upload",
            "raw_path": b"/upload",
            "query_string": b"",
            "headers": headers,
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
            "path_params": {},
        },
        receive,
    )
    return request, receive


def _upload_handler(self: Any, file: UploadFile) -> str:
    return file.filename


def _route_spec(*, method: str, max_body_bytes: int) -> RouteSpec:
    return RouteSpec(
        id=f"Upload:{method}:/upload",
        owner="Upload",
        path="/upload",
        http_method=method,
        method_name="upload",
        handler=_upload_handler,
        type_info=TypeInfo(parameters={"file": UploadFile}),
        options=RouteOptions(max_body_bytes=max_body_bytes),
    )


def _context(max_body_bytes: int) -> SimpleNamespace:
    return SimpleNamespace(
        app_name="multipart-security-test",
        default_max_body_bytes=max_body_bytes,
    )


@pytest.mark.asyncio
async def test_multipart_body_at_exact_limit_is_accepted(adapt_request: Any) -> None:
    payload = b"exact-boundary-upload"
    body, content_type = _multipart_body(payload)
    request, _receive = _request(
        method="POST",
        chunks=[body],
        content_type=content_type,
        content_length=len(body),
    )

    execution_request = await adapt_request(
        request,
        _route_spec(method="POST", max_body_bytes=len(body)),
        _context(len(body)),
    )

    upload = execution_request.payload["file"]
    assert isinstance(upload, UploadFile)
    assert await upload.read() == payload
    await upload.close()


@pytest.mark.asyncio
async def test_chunked_multipart_body_at_exact_limit_is_accepted(adapt_request: Any) -> None:
    payload = b"exact-chunked-boundary-upload"
    body, content_type = _multipart_body(payload)
    split = len(body) // 2
    request, _receive = _request(
        method="POST",
        chunks=[body[:split], body[split:]],
        content_type=content_type,
        content_length=None,
    )

    execution_request = await adapt_request(
        request,
        _route_spec(method="POST", max_body_bytes=len(body)),
        _context(len(body)),
    )

    upload = execution_request.payload["file"]
    assert isinstance(upload, UploadFile)
    assert await upload.read() == payload
    await upload.close()


@pytest.mark.asyncio
async def test_successful_multipart_parse_remains_cached_on_request(adapt_request: Any) -> None:
    body, content_type = _multipart_body()
    request, _receive = _request(
        method="POST",
        chunks=[body],
        content_type=content_type,
        content_length=len(body),
    )

    execution_request = await adapt_request(
        request,
        _route_spec(method="POST", max_body_bytes=len(body)),
        _context(len(body)),
    )

    cached_form = await request.form()
    assert cached_form["file"].filename == "payload.txt"
    await execution_request.payload["file"].close()


@pytest.mark.asyncio
async def test_declared_multipart_body_over_limit_is_rejected_before_reading(
    adapt_request: Any,
) -> None:
    body, content_type = _multipart_body()
    request, receive = _request(
        method="POST",
        chunks=[body],
        content_type=content_type,
        content_length=len(body),
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="POST", max_body_bytes=len(body) - 1),
            _context(len(body) - 1),
        )

    assert exc.value.status == 413
    assert exc.value.code == "payload_too_large"
    assert receive.calls == 0


@pytest.mark.asyncio
async def test_chunked_multipart_over_limit_closes_partial_upload(
    monkeypatch: pytest.MonkeyPatch,
    adapt_request: Any,
) -> None:
    payload = b"chunked-upload-that-crosses-the-cap"
    body, content_type = _multipart_body(payload)
    payload_start = body.index(payload)
    first_chunk_end = payload_start + 1
    chunks = [body[:first_chunk_end], body[first_chunk_end:]]
    request, _receive = _request(
        method="POST",
        chunks=chunks,
        content_type=content_type,
        content_length=None,
    )

    opened_files: list[Any] = []
    original_spooled_file = starlette_formparsers.SpooledTemporaryFile

    def tracking_spooled_file(*args: Any, **kwargs: Any) -> Any:
        file = original_spooled_file(*args, **kwargs)
        opened_files.append(file)
        return file

    monkeypatch.setattr(
        starlette_formparsers,
        "SpooledTemporaryFile",
        tracking_spooled_file,
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="POST", max_body_bytes=first_chunk_end),
            _context(first_chunk_end),
        )

    assert exc.value.status == 413
    assert exc.value.code == "payload_too_large"
    assert opened_files
    assert all(file.closed for file in opened_files)


@pytest.mark.asyncio
async def test_multipart_actual_size_is_capped_when_content_length_is_understated(
    adapt_request: Any,
) -> None:
    payload = b"understated-content-length"
    body, content_type = _multipart_body(payload)
    declared_size = len(body) - 1
    request, _receive = _request(
        method="POST",
        chunks=[body],
        content_type=content_type,
        content_length=declared_size,
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="POST", max_body_bytes=declared_size),
            _context(declared_size),
        )

    assert exc.value.status == 413
    assert exc.value.code == "payload_too_large"


@pytest.mark.asyncio
@pytest.mark.parametrize("content_length", [True, False])
async def test_multipart_body_is_rejected_for_bodyless_methods_before_parsing(
    content_length: bool,
    adapt_request: Any,
) -> None:
    body = b"this is deliberately not valid multipart data"
    content_type = "multipart/form-data; boundary=missing-from-body"
    request, _receive = _request(
        method="GET",
        chunks=[body],
        content_type=content_type,
        content_length=len(body) if content_length else None,
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="GET", max_body_bytes=len(body) + 1),
            _context(len(body) + 1),
        )

    assert exc.value.status == 422
    assert exc.value.code == "body_not_allowed"


@pytest.mark.asyncio
async def test_bodyless_method_does_not_trust_zero_content_length_with_actual_multipart_body(
    adapt_request: Any,
) -> None:
    body, content_type = _multipart_body()
    request, _receive = _request(
        method="GET",
        chunks=[body],
        content_type=content_type,
        content_length=0,
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="GET", max_body_bytes=len(body)),
            _context(len(body)),
        )

    assert exc.value.status == 422
    assert exc.value.code == "body_not_allowed"


@pytest.mark.asyncio
async def test_malformed_multipart_preserves_invalid_form_error_mapping(adapt_request: Any) -> None:
    body = b"not a multipart message"
    request, _receive = _request(
        method="POST",
        chunks=[body],
        content_type="multipart/form-data; boundary=missing-from-body",
        content_length=len(body),
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="POST", max_body_bytes=len(body)),
            _context(len(body)),
        )

    assert exc.value.status == 422
    assert exc.value.code == "invalid_form_data"


@pytest.mark.asyncio
async def test_multipart_substring_media_type_is_not_classified_as_multipart(
    adapt_request: Any,
) -> None:
    body, _content_type = _multipart_body()
    request, _receive = _request(
        method="POST",
        chunks=[body],
        content_type="multipart/form-datax; boundary=stackemic-security-boundary",
        content_length=len(body),
    )

    with pytest.raises(TransportInputError) as exc:
        await adapt_request(
            request,
            _route_spec(method="POST", max_body_bytes=len(body)),
            _context(len(body)),
        )

    assert exc.value.status == 415
    assert exc.value.code == "unsupported_media_type"


def test_both_adapters_read_a_request_with_the_same_code() -> None:
    """Each package ships its own copy, so a fix must reach both files."""

    starlette_code, fastapi_code = (
        inspect.getsource(module).split("\n", 1)[1]
        for module in (starlette_request, fastapi_request)
    )
    assert starlette_code == fastapi_code
