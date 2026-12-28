"""Stable embedding and vector-schema compatibility identities."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Type

from stackemic.embeddings.identity import EmbeddingIdentity, fingerprint_payload

from .model import VectorModel

SUPPORTED_VECTOR_METRICS = frozenset({"cosine", "l2", "dot"})


@dataclass(frozen=True)
class VectorSchemaIdentity:
    """Compatibility identity for one model-bound vector table schema."""

    metric: str
    embedding: EmbeddingIdentity | None
    payload: Mapping[str, Any]

    @property
    def fingerprint(self) -> str:
        return fingerprint_payload(self.payload)

    def as_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "embedding": self.embedding.as_dict() if self.embedding is not None else None,
            "fingerprint": self.fingerprint,
        }


def vector_metric(model_cls: Type[VectorModel]) -> str:
    spec = model_cls.get_vector_spec()
    metric = spec.get("metric", "cosine") if isinstance(spec, dict) else "cosine"
    if metric not in SUPPORTED_VECTOR_METRICS:
        supported = ", ".join(sorted(SUPPORTED_VECTOR_METRICS))
        raise ValueError(f"Unsupported vector metric {metric!r}; expected one of: {supported}")
    return str(metric)


def vector_schema_identity(
    model_cls: Type[VectorModel],
    embedding: EmbeddingIdentity | None,
    *,
    table_name: str | None = None,
) -> VectorSchemaIdentity:
    """Build deterministic persisted-schema identity for one VectorModel."""

    fields = getattr(model_cls, "__fields__", {}) or {}
    field_payload = []
    for name, info in fields.items():
        if name in {"created_at", "updated_at"} and name not in getattr(
            model_cls, "__annotations__", {}
        ):
            continue
        python_type = info.get("python_type", Any)
        type_name = getattr(python_type, "__qualname__", str(python_type))
        module = getattr(python_type, "__module__", None)
        field_payload.append(
            {
                "name": name,
                "type": f"{module}.{type_name}" if module else type_name,
                "required": not bool(info.get("has_default", False)),
            }
        )

    metric = vector_metric(model_cls)
    spec = model_cls.get_vector_spec()
    payload: dict[str, Any] = {
        "table": table_name or model_cls.resolve_tablename(),
        "fields": field_payload,
        "roles": {
            key: spec[key]
            for key in (
                "upsert_key",
                "tenant_key",
                "scope_key",
                "revision_key",
                "text_field",
            )
            if key in spec
        },
        "source": spec.get("source"),
        "source_ids": list(spec.get("source_ids") or []),
        "vector_field": model_cls.get_embedding_field(),
        "dimensions": model_cls.get_embedding_dimension(),
        "metric": metric,
        "fts": spec.get("fts"),
        "embedding": embedding._payload() if embedding is not None else None,
    }
    return VectorSchemaIdentity(metric=metric, embedding=embedding, payload=payload)


__all__ = [
    "SUPPORTED_VECTOR_METRICS",
    "VectorSchemaIdentity",
    "vector_metric",
    "vector_schema_identity",
]
