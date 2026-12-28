"""TransformersEmbedder against a tiny BERT model built in a temporary folder (no network)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from stackemic.embeddings import EmbeddingError, TransformersEmbedder

transformers = pytest.importorskip("transformers")
torch = pytest.importorskip("torch")

_WORDS = ["alpha", "beta", "gamma", "delta", "word"]
_HIDDEN = 8


def _write_model(path: Path, *, max_length: int = 32, positions: int = 64) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    vocab = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", *_WORDS]
    (path / "vocab.txt").write_text("\n".join(vocab) + "\n", encoding="utf-8")
    tokenizer = transformers.BertTokenizerFast(
        vocab_file=str(path / "vocab.txt"), model_max_length=max_length
    )
    tokenizer.save_pretrained(str(path))
    torch.manual_seed(0)
    config = transformers.BertConfig(
        vocab_size=len(vocab),
        hidden_size=_HIDDEN,
        num_hidden_layers=1,
        num_attention_heads=2,
        intermediate_size=16,
        max_position_embeddings=positions,
    )
    transformers.BertModel(config).save_pretrained(str(path))
    return path


@pytest.fixture(scope="module")
def model_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _write_model(tmp_path_factory.mktemp("tiny-bert"))


def _embedder(path: Path, **options: Any) -> TransformersEmbedder:
    options.setdefault("device", "cpu")
    return TransformersEmbedder(
        model=str(path), revision="local", dimensions=_HIDDEN, local_files_only=True, **options
    )


def test_a_batch_gives_the_same_vectors_as_single_texts(model_dir: Path) -> None:
    # Padding of the short text must not reach its mean pooling.
    texts = ["alpha", "beta gamma delta word alpha beta gamma"]
    embedder = _embedder(model_dir)

    batch = embedder.embed(texts).vectors
    single = [embedder.embed([text]).vectors[0] for text in texts]

    for together, alone in zip(batch, single):
        assert together == pytest.approx(alone, abs=1e-5)


def test_one_model_forward_per_batch(model_dir: Path) -> None:
    embedder = _embedder(model_dir)
    embedder.embed(["alpha"])
    model = embedder._model
    calls: list[int] = []
    original = model.forward

    def counting_forward(*args: Any, **kwargs: Any) -> Any:
        calls.append(int(kwargs["input_ids"].shape[0]))
        return original(*args, **kwargs)

    model.forward = counting_forward

    embedder.embed(["alpha", "beta", "gamma delta"])

    assert calls == [3]


def test_revision_and_offline_options_reach_the_tokenizer_and_the_model(
    model_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, dict[str, Any]] = {}
    for name in ("AutoTokenizer", "AutoModel"):
        loader = getattr(transformers, name)
        original = loader.from_pretrained

        def recording(
            source: Any, *args: Any, _name: str = name, _original: Any = original, **kwargs: Any
        ) -> Any:
            seen[_name] = dict(kwargs)
            kwargs.pop("revision", None)  # a local folder has no revisions
            return _original(source, *args, **kwargs)

        monkeypatch.setattr(loader, "from_pretrained", recording)

    _embedder(model_dir, trust_remote_code=False).embed(["alpha"])

    for name in ("AutoTokenizer", "AutoModel"):
        assert seen[name]["revision"] == "local"
        assert seen[name]["local_files_only"] is True
        assert seen[name]["trust_remote_code"] is False


def test_text_longer_than_the_limit_is_truncated(model_dir: Path) -> None:
    embedder = _embedder(model_dir, max_tokens=6)
    long_text = " ".join(_WORDS * 4)
    prefix = " ".join((_WORDS * 4)[:4])  # 4 words + [CLS] + [SEP] = 6 tokens

    long_batch = embedder.embed([long_text])
    prefix_batch = embedder.embed([prefix])

    assert long_batch.vectors[0] == pytest.approx(prefix_batch.vectors[0], abs=1e-5)
    assert long_batch.token_count == 6


def test_the_limit_is_the_smallest_of_tokenizer_positions_and_max_tokens(tmp_path: Path) -> None:
    path = _write_model(tmp_path / "small", max_length=32, positions=10)
    embedder = _embedder(path)

    batch = embedder.embed([" ".join(_WORDS * 10)])

    assert batch.token_count == 10


def test_normalize_gives_unit_vectors(model_dir: Path) -> None:
    vector = _embedder(model_dir, normalize=True).embed(["alpha beta"]).vectors[0]

    assert math.sqrt(sum(value * value for value in vector)) == pytest.approx(1.0, abs=1e-6)


def test_a_tokenizer_without_a_length_limit_is_rejected(tmp_path: Path) -> None:
    path = _write_model(tmp_path / "unbounded", max_length=int(1e30))

    with pytest.raises(EmbeddingError, match="declares no maximum sequence length"):
        _embedder(path).embed(["alpha"])


def test_wrong_dimensions_are_rejected(model_dir: Path) -> None:
    embedder = TransformersEmbedder(
        model=str(model_dir), revision="local", dimensions=4, local_files_only=True, device="cpu"
    )

    with pytest.raises(EmbeddingError) as error:
        embedder.embed(["alpha"])
    assert error.value.code == "embedding_result_mismatch"


def test_embedder_requires_a_model_name() -> None:
    with pytest.raises(ValueError, match="non-empty model"):
        TransformersEmbedder(model="", revision="abc", dimensions=2)
