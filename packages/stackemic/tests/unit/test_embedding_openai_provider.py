"""OpenAIEmbedder: client options and typed errors without the API key."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.embeddings import EmbeddingError, EmbeddingRuntime, OpenAIEmbedder, build_embedder

openai = pytest.importorskip("openai")
httpx2 = pytest.importorskip("httpx2")

KEY = "sk-test-secret-0123456789abcdef"
_REQUEST = httpx2.Request("POST", "https://api.example.test/v1/embeddings")
_STATUS_ERRORS = {
    400: openai.BadRequestError,
    401: openai.AuthenticationError,
    403: openai.PermissionDeniedError,
    404: openai.NotFoundError,
    422: openai.UnprocessableEntityError,
    429: openai.RateLimitError,
    500: openai.InternalServerError,
    503: openai.InternalServerError,
}


def _status_error(status: int, message: str) -> Exception:
    response = httpx2.Response(status, request=_REQUEST, headers={"x-request-id": "req-1"})
    return _STATUS_ERRORS[status](message, response=response, body=None)


class _RaisingClient:
    api_key = KEY

    def __init__(self, error: BaseException) -> None:
        def create(**_request: Any) -> Any:
            raise error

        self.embeddings = SimpleNamespace(create=create)


def _embed_error(error: BaseException) -> EmbeddingError:
    embedder = OpenAIEmbedder(model="m", revision="r", dimensions=2, client=_RaisingClient(error))
    with pytest.raises(EmbeddingError) as caught:
        embedder.embed(["text"])
    return caught.value


def _chain_text(error: BaseException) -> str:
    parts = []
    current: BaseException | None = error
    while current is not None:
        parts.append(str(current))
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return "\n".join(parts)


@pytest.mark.parametrize(
    ("status", "code", "retryable", "http_status"),
    [
        (429, "embedding_rate_limited", True, 503),
        (500, "embedding_provider_unavailable", True, 503),
        (503, "embedding_provider_unavailable", True, 503),
        (401, "embedding_auth_failed", False, 502),
        (403, "embedding_auth_failed", False, 502),
        (400, "embedding_request_rejected", False, 502),
        (404, "embedding_request_rejected", False, 502),
        (422, "embedding_request_rejected", False, 502),
    ],
)
def test_a_status_error_becomes_a_typed_error_without_the_key(
    status: int, code: str, retryable: bool, http_status: int
) -> None:
    error = _embed_error(_status_error(status, f"Error code: {status} - bad key {KEY}"))

    assert (error.code, error.retryable, error.status) == (code, retryable, http_status)
    assert f"HTTP {status}" in str(error)
    assert KEY not in _chain_text(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert error.details == {"status_code": status, "request_id": "req-1"}


def test_an_auth_error_never_repeats_the_provider_message() -> None:
    error = _embed_error(_status_error(401, "Incorrect API key provided: sk-tes***cdef"))

    assert "sk-" not in str(error)
    assert "Incorrect API key" not in str(error)


@pytest.mark.parametrize(
    "failure",
    [openai.APIConnectionError(request=_REQUEST), openai.APITimeoutError(request=_REQUEST)],
)
def test_a_connection_failure_is_a_retryable_unavailable_provider(failure: Exception) -> None:
    error = _embed_error(failure)

    assert (error.code, error.retryable, error.status) == (
        "embedding_provider_unavailable",
        True,
        503,
    )
    assert error.__cause__ is None


def test_a_compatible_client_error_with_a_status_code_is_mapped() -> None:
    class CompatibleError(Exception):
        status_code = 429

    error = _embed_error(CompatibleError(f"slow down {KEY}"))

    assert error.code == "embedding_rate_limited"
    assert KEY not in _chain_text(error)


def test_an_unrelated_exception_is_not_mapped() -> None:
    embedder = OpenAIEmbedder(
        model="m", revision="r", dimensions=2, client=_RaisingClient(ValueError("bug"))
    )

    with pytest.raises(ValueError, match="bug"):
        embedder.embed(["text"])


def test_the_runtime_keeps_the_typed_code_and_counts_the_error() -> None:
    embedder = OpenAIEmbedder(
        model="m", revision="r", dimensions=2, client=_RaisingClient(_status_error(429, "slow"))
    )
    runtime = EmbeddingRuntime({"remote": embedder})

    with pytest.raises(EmbeddingError) as caught:
        runtime.embed_sync("remote", ["text"], role="query")
    asyncio.run(runtime.stop())

    assert (caught.value.code, caught.value.retryable) == ("embedding_rate_limited", True)
    assert runtime.stats().by_embedding["remote"].errors == 1


class _RecordingOpenAI:
    created: list[dict[str, Any]] = []

    def __init__(self, **options: Any) -> None:
        type(self).created.append(options)
        self.embeddings = SimpleNamespace(
            create=lambda **request: SimpleNamespace(
                data=[
                    SimpleNamespace(index=i, embedding=[0.0, 1.0])
                    for i, _ in enumerate(request["input"])
                ],
                usage=None,
            )
        )


@pytest.fixture
def recording_openai(monkeypatch: pytest.MonkeyPatch) -> type[_RecordingOpenAI]:
    _RecordingOpenAI.created = []
    monkeypatch.setattr(openai, "OpenAI", _RecordingOpenAI)
    return _RecordingOpenAI


def test_the_client_gets_a_60_second_timeout_and_2_retries_by_default(recording_openai) -> None:
    OpenAIEmbedder(model="m", revision="r", dimensions=2, api_key=KEY).embed(["a"])

    assert recording_openai.created == [{"api_key": KEY, "timeout": 60.0, "max_retries": 2}]


def test_timeout_and_max_retries_reach_the_client(recording_openai) -> None:
    OpenAIEmbedder(
        model="m",
        revision="r",
        dimensions=2,
        base_url="http://localhost:11434/v1",
        timeout=5,
        max_retries=0,
    ).embed(["a"])

    assert recording_openai.created == [
        {"base_url": "http://localhost:11434/v1", "timeout": 5.0, "max_retries": 0}
    ]


@pytest.mark.parametrize("options", [{"timeout": 5.0}, {"max_retries": 3}])
def test_client_options_cannot_be_combined_with_an_explicit_client(options: dict) -> None:
    with pytest.raises(ValueError, match="explicit client"):
        OpenAIEmbedder(model="m", revision="r", dimensions=2, client=object(), **options)


@pytest.mark.parametrize("timeout", [0, -1.0, True, "5"])
def test_timeout_must_be_a_positive_number(timeout: object) -> None:
    with pytest.raises(ValueError, match="timeout"):
        OpenAIEmbedder(model="m", revision="r", dimensions=2, timeout=timeout)  # type: ignore[arg-type]


@pytest.mark.parametrize("max_retries", [-1, True, 1.5])
def test_max_retries_must_be_an_integer_of_zero_or_more(max_retries: object) -> None:
    with pytest.raises(ValueError, match="max_retries"):
        OpenAIEmbedder(model="m", revision="r", dimensions=2, max_retries=max_retries)  # type: ignore[arg-type]


def test_the_spec_keeps_timeout_and_max_retries() -> None:
    spec = OpenAIEmbedder(model="m", revision="r", dimensions=2, timeout=7.5, max_retries=4).spec()
    rebuilt = build_embedder(spec)

    assert (spec.options["timeout"], spec.options["max_retries"]) == (7.5, 4)
    assert (rebuilt.timeout, rebuilt.max_retries) == (7.5, 4)


def test_the_revision_is_the_model_id_sent_to_the_api(recording_openai) -> None:
    sent: list[dict[str, Any]] = []
    embedder = OpenAIEmbedder(
        model="nomic-embed-text", revision="nomic-embed-text:v1.5", dimensions=2
    )
    client = embedder._get_client()
    original = client.embeddings.create
    client.embeddings.create = lambda **request: sent.append(request) or original(**request)

    embedder.embed(["a"])

    assert sent[0]["model"] == "nomic-embed-text:v1.5"


def test_a_typed_error_keeps_its_code_through_a_worker_process_boundary() -> None:
    import pickle

    error = _embed_error(_status_error(429, "slow"))
    copy = pickle.loads(pickle.dumps(error))

    assert (copy.code, copy.retryable, copy.status, copy.details) == (
        error.code,
        error.retryable,
        error.status,
        error.details,
    )
    assert str(copy) == str(error)


def test_load_builds_the_client_without_a_request(recording_openai) -> None:
    embedder = OpenAIEmbedder(model="m", revision="r", dimensions=2, api_key=KEY)
    embedder.load()
    embedder.embed(["a"])

    assert recording_openai.created == [{"api_key": KEY, "timeout": 60.0, "max_retries": 2}]
