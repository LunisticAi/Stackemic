"""Vector model discovery and runtime metadata projection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ...core.contracts.config import ConfigGraph
from ...embeddings.identity import EmbeddingIdentity
from ...embeddings.runtime import EmbeddingRuntime
from ...vectors.identity import vector_schema_identity
from ...vectors.model import VectorModel, find_vector_model


@dataclass(frozen=True)
class VectorRuntimeMetadata:
    """Runtime metadata for a vector-enabled model configuration."""

    model_name: str
    table_name: str | None = None
    field: str | None = None
    dimension: int | None = None
    embedding_name: str | None = None
    embedding_provider: str | None = None
    embedding_model: str | None = None
    embedding_revision: str | None = None
    embedding_fingerprint: str | None = None
    schema_fingerprint: str | None = None
    metric: str = "cosine"
    provider: str | None = None
    source_model: str | None = None
    indexes: tuple[str, ...] = ()
    readiness: str = "unknown"


def extract_vector_metadata(
    config: ConfigGraph,
    *,
    backend: Any | None = None,
    backend_configs: Mapping[str, Any] | None = None,
    embeddings: EmbeddingRuntime | None = None,
) -> tuple[VectorRuntimeMetadata, ...]:
    """Extract vector runtime metadata from the configuration graph."""

    results: list[VectorRuntimeMetadata] = []
    seen: set[str] = set()
    provider = _resolve_vector_provider(backend_configs, backend)

    for model_id, model_spec in config.models.items():
        metadata = _metadata_from_model_spec(
            model_spec.name,
            model_spec,
            config=config,
            provider=provider,
            backend=backend,
            embeddings=embeddings,
        )
        if metadata is None:
            continue
        seen.add(model_id)
        seen.add(model_spec.name)
        results.append(metadata)

    owners = [
        (route.owner, route.owner_class, route.owner_qualified_name, route.handler)
        for route in config.routes
    ]
    owners.extend(
        (spec.name, spec.class_name, _qualified_name(spec), None) for spec in config.models.values()
    )

    for model_name, class_name, qualified_name, handler in owners:
        if model_name in seen:
            continue
        seen.add(model_name)
        model_cls = find_vector_model(class_name, qualified_name=qualified_name, handler=handler)
        if model_cls is None:
            continue
        table_name = _resolve_vector_table_name(model_cls, config)
        results.append(
            _metadata_from_model_class(
                model_cls,
                model_name=model_name,
                table_name=table_name,
                provider=provider,
                backend=backend,
                embeddings=embeddings,
                readiness=_vector_readiness(backend=backend, provider=provider),
            )
        )
    return tuple(results)


def _metadata_from_model_class(
    model_cls: type[VectorModel],
    *,
    model_name: str,
    table_name: str,
    provider: str | None,
    backend: Any | None,
    embeddings: EmbeddingRuntime | None,
    readiness: str,
) -> VectorRuntimeMetadata:
    embedding_name = model_cls.get_embedding_name()
    embedding_identity: EmbeddingIdentity | None = None
    if embedding_name is not None and embeddings is not None and embedding_name in embeddings.names:
        embedding_identity = embeddings.identity(embedding_name)
    schema_identity = vector_schema_identity(
        model_cls,
        embedding_identity,
        table_name=table_name,
    )
    return VectorRuntimeMetadata(
        model_name=model_name,
        table_name=table_name,
        field=model_cls.get_embedding_field(),
        dimension=model_cls.get_embedding_dimension(),
        embedding_name=embedding_name,
        embedding_provider=(embedding_identity.provider if embedding_identity else None),
        embedding_model=(embedding_identity.model if embedding_identity else None),
        embedding_revision=(embedding_identity.revision if embedding_identity else None),
        embedding_fingerprint=(embedding_identity.fingerprint if embedding_identity else None),
        schema_fingerprint=schema_identity.fingerprint,
        metric=schema_identity.metric,
        provider=provider,
        source_model=model_cls.get_source_name(),
        indexes=(table_name,),
        readiness=readiness,
    )


def _metadata_from_model_spec(
    model_name: str,
    model_spec: Any,
    *,
    config: ConfigGraph,
    provider: str | None,
    backend: Any | None,
    embeddings: EmbeddingRuntime | None,
) -> VectorRuntimeMetadata | None:
    vector = getattr(model_spec, "vector", {}) or {}
    if not isinstance(vector, dict) or not vector:
        return None

    embedding_value = vector.get("embedding")
    embedding = embedding_value if isinstance(embedding_value, dict) else {}
    table_name = _resolve_vector_table_name_from_spec(model_spec, vector, config)
    model_cls = find_vector_model(model_spec.class_name, qualified_name=_qualified_name(model_spec))
    if model_cls is not None and table_name is not None:
        return _metadata_from_model_class(
            model_cls,
            model_name=model_name,
            table_name=table_name,
            provider=provider,
            backend=backend,
            embeddings=embeddings,
            readiness=_vector_readiness(backend=backend, provider=provider),
        )
    return VectorRuntimeMetadata(
        model_name=model_name,
        table_name=table_name,
        field=str(embedding.get("field")) if embedding.get("field") else None,
        dimension=embedding.get("dimension")
        if isinstance(embedding.get("dimension"), int)
        else None,
        embedding_name=str(embedding.get("name")) if embedding.get("name") else None,
        embedding_provider=(str(embedding.get("provider")) if embedding.get("provider") else None),
        embedding_model=(str(embedding.get("model")) if embedding.get("model") else None),
        embedding_revision=(str(embedding.get("revision")) if embedding.get("revision") else None),
        embedding_fingerprint=(
            str(embedding.get("fingerprint")) if embedding.get("fingerprint") else None
        ),
        schema_fingerprint=(
            str(vector.get("schema_fingerprint")) if vector.get("schema_fingerprint") else None
        ),
        metric=str(vector.get("metric") or "cosine"),
        provider=provider,
        source_model=str(vector.get("source")) if vector.get("source") else None,
        indexes=(table_name,) if table_name else (),
        readiness=_vector_readiness(backend=backend, provider=provider),
    )


def _qualified_name(model_spec: Any) -> str:
    name = str(model_spec.qualified_name)
    return name if "." in name else ""


def _vector_readiness(*, backend: Any | None, provider: str | None) -> str:
    if backend is not None:
        return "ready"
    if provider:
        return "configured"
    return "not_ready"


def _resolve_vector_table_name_from_spec(
    model_spec: Any,
    vector: Mapping[str, Any],
    config: ConfigGraph,
) -> str | None:
    raw = vector.get("tablename") or getattr(model_spec, "tablename", None)
    if not isinstance(raw, str) or not raw:
        return None
    source = vector.get("source")
    if "{" not in raw or not isinstance(source, str):
        return raw
    source_spec = _source_model_spec(
        source,
        config,
        stack_scope_id=getattr(model_spec, "stack_scope_id", None),
    )
    if source_spec is None:
        return raw
    replacements = {
        "main": source_spec.tablename,
        "primary": source_spec.tablename,
        "primary_table": source_spec.tablename,
        "primary_name": source_spec.class_name.lower(),
    }
    resolved = raw
    for key, value in replacements.items():
        resolved = resolved.replace("{" + key + "}", str(value))
    return resolved


def _source_model_spec(
    source: str,
    config: ConfigGraph,
    *,
    stack_scope_id: str | None,
) -> Any | None:
    exact = [
        spec
        for model_id, spec in config.models.items()
        if source in {model_id, spec.id, spec.qualified_name}
        and (stack_scope_id is None or spec.stack_scope_id == stack_scope_id)
    ]
    if len(exact) == 1:
        return exact[0]
    scoped = [
        spec
        for spec in config.models.values()
        if spec.class_name == source and spec.stack_scope_id == stack_scope_id
    ]
    return scoped[0] if len(scoped) == 1 else None


def _resolve_vector_provider(
    backend_configs: Mapping[str, Any] | None,
    backend: Any | None,
) -> str | None:
    if backend_configs:
        return next(iter(backend_configs.keys()))
    name = getattr(backend, "backend_name", None)
    if isinstance(name, str) and name:
        return name
    return None


def _resolve_vector_table_name(model_cls: type[VectorModel], config: ConfigGraph) -> str:
    source_name = model_cls.get_source_name()
    if source_name:
        model_qualified_name = f"{model_cls.__module__}.{model_cls.__qualname__}"
        model_specs = [
            spec for spec in config.models.values() if spec.qualified_name == model_qualified_name
        ]
        source_spec = _source_model_spec(
            source_name,
            config,
            stack_scope_id=(model_specs[0].stack_scope_id if len(model_specs) == 1 else None),
        )
        if source_spec is not None:
            return model_cls.resolve_tablename(
                main=source_spec.tablename,
                main_name=source_spec.class_name.lower(),
            )
    tablename = getattr(model_cls, "__tablename__", model_cls.__name__.lower())
    if isinstance(tablename, str) and "{" not in tablename:
        return model_cls.resolve_tablename()
    return str(tablename)


__all__ = ["VectorRuntimeMetadata", "extract_vector_metadata"]
