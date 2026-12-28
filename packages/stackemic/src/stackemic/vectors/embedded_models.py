"""Generated vector models of embedded SQL columns."""

from __future__ import annotations

import types
from typing import Any, Literal

from stackemic.embeddings.identity import EmbeddingIdentity

from .backend import VectorError
from .embedded import EmbeddedIndexSpec, embedded_index_specs
from .model import Embed, Key, Tenant, Vector, VectorModel

_REGISTRY_ATTRIBUTE = "__stackemic_embedded_models__"
_SOURCE_ATTRIBUTE = "__embedded_source__"


def _registry(model: type) -> dict[str, type[VectorModel]]:
    registry = vars(model).get(_REGISTRY_ATTRIBUTE)
    if registry is None:
        registry = {}
        setattr(model, _REGISTRY_ATTRIBUTE, registry)
    return registry  # type: ignore[no-any-return]


def build_embedded_model(spec: EmbeddedIndexSpec, identity: EmbeddingIdentity) -> type[VectorModel]:
    """Create, or reuse, the `VectorModel` that stores the vectors of one embedded index."""

    model = spec.model
    registry = _registry(model)
    existing = registry.get(spec.index)
    if existing is not None:
        if (
            existing.get_embedding_name() != spec.embedding
            or existing.get_embedding_dimension() != identity.dimensions
        ):
            raise TypeError(
                f"{model.__name__} index {spec.index!r} was already built for embedding "
                f"{existing.get_embedding_name()!r} with {existing.get_embedding_dimension()} "
                f"dimensions; it cannot change to {spec.embedding!r} with {identity.dimensions}"
            )
        return existing

    # The markers take runtime values here, which static generic arguments cannot express.
    key: Any = Key
    tenant: Any = Tenant
    embed: Any = Embed
    literal: Any = Literal
    vector: Any = Vector
    source: Any = spec.model
    annotations: dict[str, Any] = {"id": key[str]}
    if spec.tenant_key is not None:
        annotations[spec.tenant_key] = tenant[str]
    annotations["text"] = embed[literal[spec.embedding]]
    annotations["source_hash"] = str
    annotations["vector"] = vector[identity.dimensions]

    name = f"{model.__name__}{''.join(part.title() for part in spec.index.split('_'))}Embedding"
    namespace = {
        "__module__": model.__module__,
        "__qualname__": name,
        "__tablename__": f"{source.__tablename__}__{spec.index}",
        "__source__": model.__name__,
        "__source_ids__": ["id"],
        "__annotations__": annotations,
        _SOURCE_ATTRIBUTE: model,
    }
    generated = types.new_class(name, (VectorModel,), {}, lambda ns: ns.update(namespace))
    registry[spec.index] = generated
    return generated


def resolve_embedded_model(model: Any, index: str | None = None) -> type[VectorModel]:
    """Return the generated vector model of an SQL model with embedded columns."""

    label = getattr(model, "__name__", str(model))
    specs = embedded_index_specs(model) if isinstance(model, type) else ()
    if not specs:
        raise VectorError(f"{label} has no Embedded columns")
    names = [spec.index for spec in specs]
    if index is None:
        if len(names) > 1:
            raise VectorError(f"{label} has several embedded indexes; pass index=")
        index = names[0]
    elif index not in names:
        raise VectorError(f"{label} has no embedded index {index!r}; it has {names}")
    generated = vars(model).get(_REGISTRY_ATTRIBUTE, {}).get(index)
    if generated is None:
        raise VectorError(
            f"{label} embedded index {index!r} is not configured; "
            "build the application with Stackemic(..., vectors=..., embeddings=..., jobs=...)"
        )
    return generated  # type: ignore[no-any-return]


def source_model_of(generated: Any) -> type | None:
    """Return the SQL model of a generated embedded vector model, or None."""

    return vars(generated).get(_SOURCE_ATTRIBUTE) if isinstance(generated, type) else None


def is_sql_model_with_embedded_columns(model: Any) -> bool:
    return (
        isinstance(model, type)
        and not issubclass(model, VectorModel)
        and bool(embedded_index_specs(model))
    )


__all__ = [
    "build_embedded_model",
    "is_sql_model_with_embedded_columns",
    "resolve_embedded_model",
    "source_model_of",
]
