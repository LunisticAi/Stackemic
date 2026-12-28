"""Sentence Transformers embedder."""

from __future__ import annotations

import importlib
from typing import Any, List, Sequence

from ..errors import EmbeddingError
from ..execution import ProcessExecution, ThreadExecution
from ..identity import EmbeddingIdentity
from ..protocol import EmbedderSpec, EmbeddingBatch
from ._common import resolve_device, validate_device, validate_dimensions, validate_positive_int


class SentenceTransformersEmbedder:
    """Embed text with a pinned `sentence_transformers.SentenceTransformer` model."""

    def __init__(
        self,
        model: str,
        *,
        revision: str,
        dimensions: int,
        device: str = "auto",
        local_files_only: bool = False,
        trust_remote_code: bool = False,
        max_tokens: int | None = None,
        normalize: bool = True,
        query_prefix: str = "",
        document_prefix: str = "",
        batch_size: int = 32,
        execution: ThreadExecution | ProcessExecution = ThreadExecution(),
    ) -> None:
        if not model:
            raise ValueError("SentenceTransformersEmbedder requires a non-empty model")
        if not revision:
            raise ValueError("SentenceTransformersEmbedder requires a non-empty immutable revision")
        self.model = model
        self.revision = revision
        self.dimensions = validate_positive_int(
            "SentenceTransformersEmbedder dimensions", dimensions
        )
        self.device = validate_device(device)
        self.local_files_only = local_files_only
        self.trust_remote_code = trust_remote_code
        self.max_tokens = max_tokens
        self.normalize = normalize
        self._batch_size = validate_positive_int(
            "SentenceTransformersEmbedder batch_size", batch_size
        )
        self._execution = execution
        self._identity = EmbeddingIdentity(
            provider="sentence-transformers",
            model=model,
            revision=revision,
            dimensions=self.dimensions,
            query_prefix=query_prefix,
            document_prefix=document_prefix,
            normalize=normalize,
            max_tokens=max_tokens,
        )
        self._model: Any = None

    @property
    def identity(self) -> EmbeddingIdentity:
        return self._identity

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def execution(self) -> ThreadExecution | ProcessExecution:
        return self._execution

    def spec(self) -> EmbedderSpec:
        return EmbedderSpec(
            f"{__name__}:{type(self).__name__}",
            {
                "model": self.model,
                "revision": self.revision,
                "dimensions": self.dimensions,
                "device": self.device,
                "local_files_only": self.local_files_only,
                "trust_remote_code": self.trust_remote_code,
                "max_tokens": self.max_tokens,
                "normalize": self.normalize,
                "query_prefix": self._identity.query_prefix,
                "document_prefix": self._identity.document_prefix,
                "batch_size": self._batch_size,
            },
        )

    def load(self) -> None:
        self._get_model()

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        batch = list(texts)
        if not batch:
            return EmbeddingBatch([])
        model = self._get_model()
        encoded = model.encode(
            batch,
            batch_size=len(batch),
            normalize_embeddings=self.normalize,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        vectors: List[List[float]] = [[float(x) for x in row] for row in encoded]
        if len(vectors) != len(batch):
            raise EmbeddingError(
                "SentenceTransformers response count does not match input count",
                code="embedding_result_mismatch",
            )
        for vector in vectors:
            validate_dimensions(vector, self._identity)
        return EmbeddingBatch(vectors, token_count=self._count_tokens(model, batch))

    @staticmethod
    def _count_tokens(model: Any, batch: List[str]) -> int | None:
        try:
            tokens = model.tokenize(batch)
            return int(sum(int(row.sum()) for row in tokens["attention_mask"]))
        except Exception:
            return None

    def _get_model(self) -> Any:
        if self._model is None:
            try:
                module = importlib.import_module("sentence_transformers")
            except ImportError as exc:
                raise EmbeddingError(
                    "SentenceTransformersEmbedder requires stackemic-core[sentence-transformers]",
                    code="embedding_failed",
                ) from exc
            model = module.SentenceTransformer(
                self.model,
                revision=self.revision,
                device=resolve_device(self.device),
                trust_remote_code=self.trust_remote_code,
                local_files_only=self.local_files_only,
            )
            if self.max_tokens is not None:
                model.max_seq_length = min(self.max_tokens, model.max_seq_length)
            self._model = model
        return self._model
