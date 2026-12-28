# `stackemic.embeddings.providers`

Concrete `Embedder` implementations.

## Primary responsibilities
- `DeterministicEmbedder`: hash-based vectors for tests and examples; no model download.
- `TransformersEmbedder`: a Hugging Face `AutoTokenizer` and `AutoModel` with one forward pass per batch, attention-mask mean pooling, device choice, `local_files_only` and `trust_remote_code` on both loaders, token truncation, and normalization (`stackemic-core[transformers]`).
- `SentenceTransformersEmbedder`: a `sentence-transformers` model with the same options (`stackemic-core[sentence-transformers]`).
- `OpenAIEmbedder`: an OpenAI-compatible embeddings endpoint with `base_url`, `request_dimensions`, `timeout`, and `max_retries`; `revision` is the exact model id sent to the API, and failures become typed `EmbeddingError` codes without the key (`stackemic-core[openai]`).

## Design rule
Each provider imports its optional library on first use, exposes an exact `EmbeddingIdentity`, and returns an `EmbeddingBatch` from `embed(texts)`. Shared validation lives in `_common.py`. A provider never adds role prefixes; `EmbeddingRuntime` does.
