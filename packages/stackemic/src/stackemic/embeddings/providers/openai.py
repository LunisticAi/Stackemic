"""OpenAI and OpenAI-compatible embedding provider."""

from __future__ import annotations

import importlib
import re
from typing import Any, List, Sequence

from ..errors import EmbeddingError
from ..execution import ProcessExecution, ThreadExecution
from ..identity import EmbeddingIdentity
from ..protocol import EmbedderSpec, EmbeddingBatch
from ._common import validate_dimensions, validate_positive_int

_DEFAULT_TIMEOUT_SECONDS = 60.0
_DEFAULT_MAX_RETRIES = 2
_SECRET_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_\-*]{4,}")


class OpenAIEmbedder:
    """OpenAI embeddings with a lazy client.

    `revision` is the exact model id sent to the API; `model` names the model family in the
    identity. Point `base_url` at an OpenAI-compatible server (Ollama, LiteLLM, TEI). Set
    `request_dimensions=False` when that server rejects the `dimensions` field.

    The OpenAI client retries rate limits and server errors `max_retries` times with
    backoff and `Retry-After`; each request waits at most `timeout` seconds. A failure that
    remains becomes an `EmbeddingError` with a typed code, and the API key never appears in it.
    """

    provider = "openai"

    def __init__(
        self,
        *,
        model: str,
        revision: str,
        dimensions: int,
        api_key: str | None = None,
        base_url: str | None = None,
        client: Any = None,
        request_dimensions: bool = True,
        query_prefix: str = "",
        document_prefix: str = "",
        batch_size: int = 256,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError("OpenAIEmbedder requires a non-empty model")
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("OpenAIEmbedder requires a non-empty immutable revision")
        self.model = model.strip()
        self.revision = revision.strip()
        self.dimensions = validate_positive_int("OpenAIEmbedder dimensions", dimensions)
        self.api_key = api_key
        self.base_url = base_url
        self.request_dimensions = request_dimensions
        self._batch_size = validate_positive_int("OpenAIEmbedder batch_size", batch_size)
        if client is not None and (timeout is not None or max_retries is not None):
            raise ValueError(
                "OpenAIEmbedder timeout and max_retries configure the client that it builds; "
                "set them on an explicit client instead"
            )
        self.timeout = _DEFAULT_TIMEOUT_SECONDS if timeout is None else _timeout(timeout)
        self.max_retries = _DEFAULT_MAX_RETRIES if max_retries is None else _retries(max_retries)
        self._client = client
        self._identity = EmbeddingIdentity(
            provider=self.provider,
            model=self.model,
            revision=self.revision,
            dimensions=self.dimensions,
            query_prefix=query_prefix,
            document_prefix=document_prefix,
        )

    @property
    def identity(self) -> EmbeddingIdentity:
        return self._identity

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def execution(self) -> ThreadExecution | ProcessExecution:
        return ThreadExecution()

    def spec(self) -> EmbedderSpec:
        if self._client is not None:
            raise EmbeddingError(
                "OpenAIEmbedder with an explicit client cannot run in a worker process",
                code="embedding_not_spawnable",
            )
        return EmbedderSpec(
            f"{__name__}:{type(self).__name__}",
            {
                "model": self.model,
                "revision": self.revision,
                "dimensions": self.dimensions,
                "api_key": self.api_key,
                "base_url": self.base_url,
                "request_dimensions": self.request_dimensions,
                "query_prefix": self._identity.query_prefix,
                "document_prefix": self._identity.document_prefix,
                "batch_size": self._batch_size,
                "timeout": self.timeout,
                "max_retries": self.max_retries,
            },
        )

    def load(self) -> None:
        """Build the client. No request goes to the provider."""

        self._get_client()

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        batch = list(texts)
        if not batch:
            return EmbeddingBatch([])
        request: dict[str, Any] = {"model": self.revision, "input": batch}
        if self.request_dimensions:
            request["dimensions"] = self.dimensions
        client = self._get_client()
        try:
            response = client.embeddings.create(**request)
        except Exception as exc:
            error = self._typed_error(exc, client)
            if error is None:
                raise
            raise error from None
        data = getattr(response, "data", None)
        if not isinstance(data, list) or len(data) != len(batch):
            raise EmbeddingError(
                "OpenAI embedding response count does not match input count",
                code="embedding_result_mismatch",
            )
        indexes = [getattr(item, "index", None) for item in data]
        if (
            any(isinstance(index, bool) or not isinstance(index, int) for index in indexes)
            or len(set(indexes)) != len(indexes)
            or set(indexes) != set(range(len(batch)))
        ):
            raise EmbeddingError(
                "OpenAI embedding response indexes do not match input order",
                code="embedding_result_mismatch",
            )
        vectors: List[List[float]] = [[] for _ in batch]
        for item in data:
            values = getattr(item, "embedding", None)
            if values is None:
                raise EmbeddingError(
                    "OpenAI embedding response contains no embedding",
                    code="embedding_result_mismatch",
                )
            vector = [float(value) for value in values]
            validate_dimensions(vector, self._identity)
            vectors[int(item.index)] = vector
        tokens = getattr(getattr(response, "usage", None), "prompt_tokens", None)
        return EmbeddingBatch(vectors, token_count=tokens)

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            openai = importlib.import_module("openai")
        except ImportError as exc:
            raise EmbeddingError(
                "OpenAIEmbedder requires stackemic-core[openai]", code="embedding_failed"
            ) from exc
        options: dict[str, Any] = {}
        if self.api_key is not None:
            options["api_key"] = self.api_key
        if self.base_url is not None:
            options["base_url"] = self.base_url
        options["timeout"] = self.timeout
        options["max_retries"] = self.max_retries
        self._client = openai.OpenAI(**options)
        return self._client

    def _typed_error(self, exc: Exception, client: Any) -> EmbeddingError | None:
        """Map a client failure to a typed `EmbeddingError`, or None when it is not one."""

        status = getattr(exc, "status_code", None)
        if isinstance(status, bool) or not isinstance(status, int):
            status = None
        if status is None and not _is_connection_error(exc):
            return None
        details = {"status_code": status, "request_id": getattr(exc, "request_id", None)}
        if status is None:
            return EmbeddingError(
                f"OpenAI embedding provider is unreachable: {type(exc).__name__}",
                code="embedding_provider_unavailable",
                details=details,
            )
        if status in (401, 403):
            # The provider message can echo part of the key; keep only the status.
            return EmbeddingError(
                f"OpenAI embedding authentication failed (HTTP {status})",
                code="embedding_auth_failed",
                details=details,
            )
        if status == 429:
            code = "embedding_rate_limited"
        elif status >= 500:
            code = "embedding_provider_unavailable"
        else:
            code = "embedding_request_rejected"
        message = _redact(str(exc), (self.api_key, getattr(client, "api_key", None)))
        return EmbeddingError(
            f"OpenAI embedding request failed (HTTP {status}): {message}",
            code=code,
            details=details,
        )


def _timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError("OpenAIEmbedder timeout must be a positive number of seconds")
    return float(value)


def _retries(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("OpenAIEmbedder max_retries must be an integer >= 0")
    return value


def _is_connection_error(exc: Exception) -> bool:
    try:
        openai = importlib.import_module("openai")
    except ImportError:
        return False
    return isinstance(exc, openai.APIConnectionError)


def _redact(message: str, secrets: Sequence[Any]) -> str:
    for secret in secrets:
        if isinstance(secret, str) and secret:
            message = message.replace(secret, "[redacted]")
    return _SECRET_PATTERN.sub("[redacted]", message)
