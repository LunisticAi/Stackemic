"""Hugging Face Transformers embedder: a pinned AutoModel with attention-mask mean pooling."""

from __future__ import annotations

import importlib
from typing import Any, List, Sequence

from ..errors import EmbeddingError
from ..execution import ProcessExecution, ThreadExecution
from ..identity import EmbeddingIdentity
from ..protocol import EmbedderSpec, EmbeddingBatch
from ._common import (
    model_max_tokens,
    resolve_device,
    validate_device,
    validate_dimensions,
    validate_positive_int,
)


class TransformersEmbedder:
    """Embed text with a pinned Transformers `AutoModel` and attention-mask mean pooling.

    One call runs one forward pass for the whole batch on the resolved device. Every input is
    truncated to the smallest of `max_tokens`, the tokenizer limit, and the model position
    table, so the vector of a longer text represents only its leading tokens. `revision`,
    `local_files_only`, and `trust_remote_code` reach both the tokenizer and the model.
    """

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
        normalize: bool = False,
        query_prefix: str = "",
        document_prefix: str = "",
        batch_size: int = 32,
        execution: ThreadExecution | ProcessExecution = ThreadExecution(),
    ) -> None:
        if not model:
            raise ValueError("TransformersEmbedder requires a non-empty model")
        if not revision:
            raise ValueError("TransformersEmbedder requires a non-empty immutable revision")
        self.model = model
        self.revision = revision
        self.dimensions = validate_positive_int("TransformersEmbedder dimensions", dimensions)
        self.device = validate_device(device)
        self.local_files_only = local_files_only
        self.trust_remote_code = trust_remote_code
        self.max_tokens = max_tokens
        self.normalize = normalize
        self._batch_size = validate_positive_int("TransformersEmbedder batch_size", batch_size)
        self._execution = execution
        self._identity = EmbeddingIdentity(
            provider="transformers",
            model=model,
            revision=revision,
            dimensions=self.dimensions,
            query_prefix=query_prefix,
            document_prefix=document_prefix,
            normalize=normalize,
            max_tokens=max_tokens,
        )
        self._torch: Any = None
        self._tokenizer: Any = None
        self._model: Any = None
        self._device = "cpu"
        self._token_limit = 0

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
        self._load()

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        """Embed one batch with one forward pass.

        Token vectors are averaged over the attention mask, so the padding of a short text in
        a batch never reaches its vector.
        """

        batch = list(texts)
        if not batch:
            return EmbeddingBatch([])
        torch, tokenizer, model = self._load()
        encoded = tokenizer(
            batch,
            padding=True,
            truncation=True,
            max_length=self._token_limit,
            return_tensors="pt",
        )
        encoded = {key: value.to(self._device) for key, value in encoded.items()}
        with torch.inference_mode():
            hidden = model(**encoded).last_hidden_state
        mask = encoded["attention_mask"].unsqueeze(-1).to(hidden.dtype)
        pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)
        if self.normalize:
            pooled = torch.nn.functional.normalize(pooled, p=2, dim=1)
        vectors: List[List[float]] = pooled.to(dtype=torch.float32, device="cpu").tolist()
        if len(vectors) != len(batch):
            raise EmbeddingError(
                "Transformers embedding response count does not match input count",
                code="embedding_result_mismatch",
            )
        for vector in vectors:
            validate_dimensions(vector, self._identity)
        return EmbeddingBatch(vectors, token_count=int(encoded["attention_mask"].sum()))

    def _load(self) -> tuple[Any, Any, Any]:
        if self._model is None:
            try:
                transformers = importlib.import_module("transformers")
                torch = importlib.import_module("torch")
            except ImportError as exc:
                raise EmbeddingError(
                    "TransformersEmbedder requires stackemic-core[transformers]",
                    code="embedding_failed",
                ) from exc
            options = {
                "revision": self.revision,
                "local_files_only": self.local_files_only,
                "trust_remote_code": self.trust_remote_code,
            }
            tokenizer = transformers.AutoTokenizer.from_pretrained(self.model, **options)
            model = transformers.AutoModel.from_pretrained(self.model, **options)
            limit = model_max_tokens(tokenizer, model.config, self.model)
            self._token_limit = min(self.max_tokens, limit) if self.max_tokens else limit
            self._device = resolve_device(self.device)
            model.to(self._device)
            model.eval()
            self._torch, self._tokenizer, self._model = torch, tokenizer, model
        return self._torch, self._tokenizer, self._model
