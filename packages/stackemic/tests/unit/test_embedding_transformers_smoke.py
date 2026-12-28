from __future__ import annotations

import importlib.util
import math
import os
from pathlib import Path

import pytest
from stackemic.embeddings import TransformersEmbedder

from tools.optional_test_requirements import optional_tests_required, require_or_skip

# Longer than the 512-token position table of BERT-family embedding models.
LONG_TEXT = "word " * 600
SHORT_TEXT = "stackemic local transformers smoke"


DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _local_model_path() -> Path:
    if (
        importlib.util.find_spec("transformers") is None
        or importlib.util.find_spec("torch") is None
    ):
        require_or_skip("transformers and torch are required: install stackemic-core[transformers]")

    model_path = os.environ.get("STACKEMIC_TRANSFORMERS_MODEL_PATH")
    if model_path:
        path = Path(model_path)
        if not path.exists():
            require_or_skip(f"local Transformers model path does not exist: {path}")
        return path

    from huggingface_hub import snapshot_download

    # A required run may download the model once; other runs use only the local cache.
    try:
        return Path(
            snapshot_download(DEFAULT_MODEL, local_files_only=not optional_tests_required())
        )
    except Exception as exc:  # noqa: BLE001 - any cache or network failure means no model
        require_or_skip(
            f"{DEFAULT_MODEL} is not in the Hugging Face cache ({type(exc).__name__}); set "
            "STACKEMIC_TRANSFORMERS_MODEL_PATH or STACKEMIC_REQUIRE_OPTIONAL_TESTS=1"
        )


def _dimensions() -> int:
    return int(os.environ.get("STACKEMIC_TRANSFORMERS_DIMENSIONS", "384"))


def _local_embedder(path: Path) -> TransformersEmbedder:
    return TransformersEmbedder(
        model=str(path),
        revision="local-pinned-model",
        dimensions=_dimensions(),
    )


def _assert_finite_vector(vector: list[float]) -> None:
    assert len(vector) == _dimensions()
    assert all(isinstance(value, float) and math.isfinite(value) for value in vector)


@pytest.mark.integration
@pytest.mark.slow
def test_transformers_embedder_smoke_with_local_model() -> None:
    vector = _local_embedder(_local_model_path()).embed([SHORT_TEXT]).vectors[0]

    _assert_finite_vector(vector)


@pytest.mark.integration
@pytest.mark.slow
def test_transformers_embedder_truncates_inputs_longer_than_the_model_limit() -> None:
    embedder = _local_embedder(_local_model_path())

    _assert_finite_vector(embedder.embed([LONG_TEXT]).vectors[0])
    vectors = embedder.embed([LONG_TEXT, SHORT_TEXT]).vectors

    assert len(vectors) == 2
    for vector in vectors:
        _assert_finite_vector(vector)
    assert vectors[1] == pytest.approx(embedder.embed([SHORT_TEXT]).vectors[0], abs=1e-6)


@pytest.mark.integration
@pytest.mark.slow
def test_transformers_truncation_leaves_short_input_vectors_unchanged() -> None:
    path = _local_model_path()
    import numpy as np
    import transformers

    untruncated = transformers.pipeline("feature-extraction", model=str(path), tokenizer=str(path))
    expected = np.asarray(untruncated(SHORT_TEXT))[0].mean(axis=0).tolist()

    assert _local_embedder(path).embed([SHORT_TEXT]).vectors[0] == pytest.approx(expected, abs=1e-6)
