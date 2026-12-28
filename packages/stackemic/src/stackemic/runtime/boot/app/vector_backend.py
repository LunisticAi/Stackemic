from __future__ import annotations

from typing import Any

from stackemic.embeddings.runtime import EmbeddingRuntime
from stackemic.vectors.model import VectorModel
from stackemic.vectors.provider import VectorBackendBuildResult


def configure_vector_backend_runtime_state(instance: Any) -> None:
    """Build the active vector backend from ``Stackemic(..., vectors=...)``."""

    instance.vector_backend = None
    instance.vector_backend_configs = {}
    instance.vector_backend_name = None

    provider = getattr(instance, "vector_backend_provider", None)
    if provider is None or not bool(getattr(provider, "enabled", True)):
        return
    name = str(getattr(provider, "name", "")).strip()
    if not name:
        raise TypeError("Stackemic(..., vectors=...) requires a named vector backend.")
    if not callable(getattr(provider, "build_vector_backend", None)):
        raise TypeError("Stackemic(..., vectors=...) requires build_vector_backend().")
    if not callable(getattr(provider, "vector_backend_config", None)):
        raise TypeError("Stackemic(..., vectors=...) requires vector_backend_config().")
    if not callable(getattr(provider, "check_vector_readiness", None)):
        raise TypeError("Stackemic(..., vectors=...) requires check_vector_readiness().")
    _validate_model_embeddings(instance, instance.embedding_runtime)
    result = provider.build_vector_backend(files=instance.files)
    if isinstance(result, VectorBackendBuildResult):
        backend = result.backend
        metadata = dict(result.metadata)
    else:
        backend = result
        metadata = {}
    if backend is None:
        raise TypeError(f"Vector backend '{name}' returned no runtime backend.")

    metadata.update(dict(provider.vector_backend_config()))
    metadata.setdefault("provider", name)
    instance.vector_backend = backend
    instance.vector_backend_configs = {name: metadata}
    instance.vector_backend_name = name
    provided = set(getattr(instance, "provided_runtime_capabilities", set()) or set())
    provided.add("vectors")
    instance.provided_runtime_capabilities = provided


def _validate_model_embeddings(instance: Any, embeddings: EmbeddingRuntime) -> None:
    seen: set[type[VectorModel]] = set()
    for stack in tuple(getattr(instance, "_stacks", ()) or ()):
        models = tuple(getattr(stack, "get_models", lambda: ())() or ())
        for model in models:
            if not isinstance(model, type) or not issubclass(model, VectorModel) or model in seen:
                continue
            seen.add(model)
            name = model.get_embedding_name()
            if name is None:
                continue
            if name not in embeddings.names:
                raise TypeError(f"{model.__name__} selects unknown embedding {name!r}")
            provider_dimensions = embeddings.identity(name).dimensions
            model_dimensions = model.get_embedding_dimension()
            if provider_dimensions != model_dimensions:
                raise TypeError(
                    f"{model.__name__} selects embedding {name!r}, which declares "
                    f"{provider_dimensions} dimensions, but its vector field is "
                    f"Vector[{model_dimensions}]"
                )


__all__ = ["configure_vector_backend_runtime_state"]
