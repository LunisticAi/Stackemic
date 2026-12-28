from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest
from stackemic.embeddings import (
    DeterministicEmbedder,
    EmbeddingError,
    OpenAIEmbedder,
    ProcessExecution,
    SentenceTransformersEmbedder,
    ThreadExecution,
    TransformersEmbedder,
    build_embedder,
)
from stackemic.embeddings.providers._common import resolve_device

_REAL_IMPORT = importlib.import_module


def _fake_modules(monkeypatch, **modules):
    def fake_import(name, package=None):
        if name in modules:
            return modules[name]
        return _REAL_IMPORT(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_import)


def _torch(*, cuda=False, mps=False):
    return SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: cuda),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: mps)),
    )


def test_deterministic_embedder_keeps_the_sha256_hashing():
    batch = DeterministicEmbedder(dimensions=3).embed(["hello"])
    assert batch.token_count is None
    assert batch.vectors == [[-0.6488554803654552, 0.8929970706813037, -0.3927498236298561]]
    assert (
        DeterministicEmbedder(3).embed(["a", "b"]).vectors[0]
        == DeterministicEmbedder(3).embed(["a"]).vectors[0]
    )


def test_deterministic_identity_and_spec_round_trip():
    embedder = DeterministicEmbedder(
        4, query_prefix="q: ", document_prefix="d: ", batch_size=7, execution=ProcessExecution()
    )
    assert embedder.identity.query_prefix == "q: "
    assert embedder.batch_size == 7
    rebuilt = build_embedder(embedder.spec())
    assert rebuilt.identity == embedder.identity
    assert rebuilt.batch_size == 7
    assert isinstance(rebuilt.execution, ThreadExecution)


@pytest.mark.parametrize(
    ("cuda", "mps", "expected"), [(True, True, "cuda"), (False, True, "mps"), (False, False, "cpu")]
)
def test_device_auto_resolution(monkeypatch, cuda, mps, expected):
    _fake_modules(monkeypatch, torch=_torch(cuda=cuda, mps=mps))
    assert resolve_device("auto") == expected
    assert resolve_device("cuda:1") == "cuda:1"


@pytest.mark.parametrize("cls", [TransformersEmbedder, SentenceTransformersEmbedder])
def test_invalid_device_is_rejected(cls):
    with pytest.raises(ValueError):
        cls("m", revision="r", dimensions=2, device="gpu")


class _FakeSentenceModel:
    max_seq_length = 512

    def __init__(self, name, **kwargs):
        self.name = name
        self.kwargs = kwargs
        self.encode_kwargs = None

    def encode(self, texts, **kwargs):
        self.encode_kwargs = kwargs
        return [[1.0, 0.0] for _ in texts]

    def tokenize(self, texts):
        return {"attention_mask": [SimpleNamespace(sum=lambda: 2) for _ in texts]}


def test_sentence_transformers_options(monkeypatch):
    models = []

    def factory(name, **kwargs):
        models.append(_FakeSentenceModel(name, **kwargs))
        return models[-1]

    _fake_modules(
        monkeypatch,
        sentence_transformers=SimpleNamespace(SentenceTransformer=factory),
        torch=_torch(),
    )
    embedder = SentenceTransformersEmbedder(
        "m",
        revision="r",
        dimensions=2,
        local_files_only=True,
        trust_remote_code=True,
        max_tokens=64,
    )
    batch = embedder.embed(["a", "b"])
    model = models[0]
    assert model.kwargs == {
        "revision": "r",
        "device": "cpu",
        "trust_remote_code": True,
        "local_files_only": True,
    }
    assert model.max_seq_length == 64
    assert model.encode_kwargs["normalize_embeddings"] is True
    assert batch.vectors == [[1.0, 0.0], [1.0, 0.0]]
    assert batch.token_count == 4


def test_sentence_transformers_missing_package_message(monkeypatch):
    def fail(name, package=None):
        if name == "sentence_transformers":
            raise ImportError(name)
        return _REAL_IMPORT(name, package)

    monkeypatch.setattr(importlib, "import_module", fail)
    with pytest.raises(EmbeddingError, match=r"stackemic-core\[sentence-transformers\]"):
        SentenceTransformersEmbedder("m", revision="r", dimensions=2).embed(["x"])


class _FakeOpenAIClient:
    def __init__(self, dimensions=2):
        self.requests = []
        self.dimensions = dimensions
        self.embeddings = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.requests.append(request)
        data = [
            SimpleNamespace(index=i, embedding=[float(i)] * self.dimensions)
            for i, _ in enumerate(request["input"])
        ]
        return SimpleNamespace(data=data, usage=SimpleNamespace(prompt_tokens=11))


def test_openai_request_dimensions_and_usage():
    client = _FakeOpenAIClient()
    embedder = OpenAIEmbedder(model="m", revision="r", dimensions=2, client=client)
    batch = embedder.embed(["a", "b"])
    assert client.requests[0]["dimensions"] == 2
    assert batch.token_count == 11
    assert batch.vectors == [[0.0, 0.0], [1.0, 1.0]]

    compatible = _FakeOpenAIClient()
    OpenAIEmbedder(
        model="m", revision="r", dimensions=2, client=compatible, request_dimensions=False
    ).embed(["a"])
    assert "dimensions" not in compatible.requests[0]


def test_openai_spec_needs_no_client():
    with pytest.raises(EmbeddingError) as error:
        OpenAIEmbedder(model="m", revision="r", dimensions=2, client=object()).spec()
    assert error.value.code == "embedding_not_spawnable"
    spec = OpenAIEmbedder(model="m", revision="r", dimensions=2, base_url="http://x").spec()
    assert spec.options["base_url"] == "http://x"
    assert isinstance(build_embedder(spec), OpenAIEmbedder)


def test_openai_dimension_mismatch_uses_result_mismatch_code():
    embedder = OpenAIEmbedder(
        model="m", revision="r", dimensions=3, client=_FakeOpenAIClient(dimensions=2)
    )
    with pytest.raises(EmbeddingError) as error:
        embedder.embed(["a"])
    assert error.value.code == "embedding_result_mismatch"


def test_sentence_transformers_load_builds_the_model_once(monkeypatch):
    models = []

    def factory(name, **kwargs):
        models.append(_FakeSentenceModel(name, **kwargs))
        return models[-1]

    _fake_modules(
        monkeypatch,
        sentence_transformers=SimpleNamespace(SentenceTransformer=factory),
        torch=_torch(),
    )
    embedder = SentenceTransformersEmbedder("m", revision="r", dimensions=2)
    embedder.load()
    assert len(models) == 1
    embedder.embed(["a"])
    assert len(models) == 1


def test_deterministic_load_does_nothing():
    embedder = DeterministicEmbedder(dimensions=3)
    assert embedder.load() is None
    assert embedder.embed(["a"]).vectors == DeterministicEmbedder(dimensions=3).embed(["a"]).vectors
