"""Helpers shared by the embedding providers."""

from __future__ import annotations

import importlib
import math
import re
from typing import Any, Sequence, TypeGuard

from ..errors import EmbeddingError
from ..identity import EmbeddingIdentity

# transformers' VERY_LARGE_INTEGER: tokenizers that declare no length limit report it.
UNBOUNDED_TOKENIZER_LENGTH = int(1e30)

_DEVICE_PATTERN = re.compile(r"^(auto|cpu|mps|cuda|cuda:\d+)$")


def validate_device(device: str) -> str:
    """Return `device` when it is `auto`, `cpu`, `mps`, `cuda`, or `cuda:<int>`."""

    if not isinstance(device, str) or _DEVICE_PATTERN.match(device) is None:
        raise ValueError(
            f"device must be 'auto', 'cpu', 'mps', 'cuda', or 'cuda:<index>', got {device!r}"
        )
    return device


def resolve_device(device: str) -> str:
    """Resolve `auto` to the best available torch device."""

    if device != "auto":
        return device
    torch = importlib.import_module("torch")
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


def validate_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def validate_dimensions(vector: Sequence[float], identity: EmbeddingIdentity) -> None:
    """Raise when a vector has the wrong length or non-finite values."""

    if len(vector) != identity.dimensions:
        raise EmbeddingError(
            f"Embedding dimension mismatch: expected {identity.dimensions}, got {len(vector)}",
            code="embedding_result_mismatch",
        )
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in vector
    ):
        raise EmbeddingError(
            "Embedding values must be finite numbers", code="embedding_result_mismatch"
        )


def is_bounded_token_limit(value: Any) -> TypeGuard[int]:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value < UNBOUNDED_TOKENIZER_LENGTH
    )


def model_max_tokens(tokenizer: Any, config: Any, model: str) -> int:
    """Return the longest token sequence the pinned tokenizer and model both accept."""

    tokenizer_limit = getattr(tokenizer, "model_max_length", None)
    if not is_bounded_token_limit(tokenizer_limit):
        raise EmbeddingError(
            f"Transformers tokenizer for model {model!r} declares no maximum sequence length; "
            "pin a model revision whose tokenizer sets model_max_length",
            code="embedding_failed",
        )
    position_limit = getattr(config, "max_position_embeddings", None)
    if is_bounded_token_limit(position_limit):
        return min(tokenizer_limit, position_limit)
    return tokenizer_limit
