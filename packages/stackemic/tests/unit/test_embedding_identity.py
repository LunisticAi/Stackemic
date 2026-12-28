from __future__ import annotations

import pytest
from stackemic.embeddings import (
    EmbedderSpec,
    EmbeddingBatch,
    EmbeddingError,
    EmbeddingIdentity,
    ProcessExecution,
    ThreadExecution,
    build_embedder,
)


def _identity(**overrides):
    values = {"provider": "p", "model": "m", "revision": "1", "dimensions": 3}
    values.update(overrides)
    return EmbeddingIdentity(**values)


@pytest.mark.parametrize(
    "change",
    [
        {"query_prefix": "q: "},
        {"document_prefix": "d: "},
        {"normalize": True},
        {"max_tokens": 128},
    ],
)
def test_fingerprint_changes_for_every_vector_changing_field(change):
    assert _identity().fingerprint != _identity(**change).fingerprint


@pytest.mark.parametrize(
    "change",
    [{"max_tokens": 0}, {"max_tokens": True}, {"query_prefix": 1}, {"document_prefix": None}],
)
def test_identity_validation_rejects_bad_values(change):
    with pytest.raises(ValueError):
        _identity(**change)


def test_prefixes_are_not_stripped_and_may_be_empty():
    assert _identity(query_prefix=" q ").query_prefix == " q "
    assert _identity(query_prefix="").query_prefix == ""


def test_as_dict_has_all_payload_fields_and_fingerprint():
    payload = _identity(max_tokens=8).as_dict()
    assert set(payload) == {
        "provider",
        "model",
        "revision",
        "dimensions",
        "query_prefix",
        "document_prefix",
        "normalize",
        "max_tokens",
        "fingerprint",
    }


@pytest.mark.parametrize(
    "options",
    [
        {"workers": 0},
        {"workers": 2, "query_workers": 2},
        {"query_workers": -1},
        {"idle_stop_seconds": 0},
        {"memory_limit_mb": 0},
    ],
)
def test_process_execution_validation(options):
    with pytest.raises(ValueError):
        ProcessExecution(**options)


def test_execution_defaults():
    assert ThreadExecution() == ThreadExecution()
    execution = ProcessExecution(workers=2, query_workers=1, memory_limit_mb=512)
    assert execution.idle_stop_seconds == 300.0


class _RecordingEmbedder:
    def __init__(self, dimensions: int = 2) -> None:
        self.dimensions = dimensions

    identity = property(lambda self: _identity(dimensions=self.dimensions))
    batch_size = 4
    execution = ThreadExecution()

    def spec(self):
        return EmbedderSpec(f"{__name__}:_RecordingEmbedder", {"dimensions": self.dimensions})

    def load(self):
        return None

    def embed(self, texts):
        return EmbeddingBatch([[0.0] * self.dimensions for _ in texts])


def test_build_embedder_round_trip():
    built = build_embedder(_RecordingEmbedder(5).spec())
    assert isinstance(built, _RecordingEmbedder)
    assert built.dimensions == 5


def test_build_embedder_rejects_non_embedders_and_bad_factories():
    with pytest.raises(EmbeddingError) as bad_factory:
        build_embedder(EmbedderSpec("no-colon", {}))
    assert bad_factory.value.code == "embedding_not_spawnable"
    with pytest.raises(EmbeddingError) as not_embedder:
        build_embedder(EmbedderSpec("collections:OrderedDict", {}))
    assert not_embedder.value.code == "embedding_not_spawnable"
