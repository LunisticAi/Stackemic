"""Rules that every vector backend shares: scores, vector checks, field types and scan cursors.

A backend package imports this module, so that two backends answer one query with the same
score scale, refuse the same input, and give scans the same contract.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from .backend import VectorDimensionMismatchError, VectorError
from .query import VectorQuery


def vector_column_for(query: VectorQuery) -> str:
    """The name of the vector field that a query reads."""

    if query.vector_field:
        return query.vector_field
    get_embedding_field = getattr(query._model_cls, "get_embedding_field", None)
    if callable(get_embedding_field):
        return str(get_embedding_field() or "vector")
    return "vector"


def bound_index_name(query: VectorQuery) -> str:
    """The index of the model of a query that is ready to run."""

    if query._model_cls is None:
        raise VectorError("VectorQuery has no bound model. Use .from_model() first.")
    if query.mode is None:
        raise VectorError(
            "No search mode set. Call .semantic(), .fts(), .fuzzy(), or .hybrid() first."
        )
    return query._model_cls.resolve_tablename()


def require_one_batch(queries: Sequence[VectorQuery]) -> str:
    """Check that semantic queries can run as one batch, and return the name of their index."""

    first = queries[0]
    if first._model_cls is None:
        raise VectorError("VectorQuery has no bound model. Use .from_model() first.")
    if any(
        query._model_cls is not first._model_cls or query.mode != "semantic" for query in queries
    ):
        raise VectorError("query_many() requires semantic queries bound to one model")
    shared = (first.filters, first.select_fields, first.limit_count, first.vector_field)
    if any(
        (query.filters, query.select_fields, query.limit_count, query.vector_field) != shared
        for query in queries[1:]
    ):
        raise VectorError("query_many() requires shared filters, selection, field, and limit")
    return bound_index_name(first)


def validate_vector(values: Sequence[Any], *, dimension: int, metric: str) -> None:
    """Refuse a vector of another size, with a value that is not finite, or without a direction."""

    if len(values) != dimension:
        raise VectorDimensionMismatchError(dimension, len(values))
    if not len(values) or any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in values
    ):
        raise VectorError("Vector values must be a non-empty sequence of finite numbers")
    if metric == "cosine" and not any(float(value) != 0.0 for value in values):
        raise VectorError("Cosine vectors must have non-zero norm")


def semantic_score(distance: float, metric: str) -> tuple[float, str]:
    """Map a distance to a higher-is-better score in ``[-1, 1]``, and name the kind of score."""

    if not math.isfinite(distance):
        raise VectorError("Semantic vector result contains a non-finite distance")
    if metric == "cosine":
        # A distance can round a hair past 0 or 2; the similarity stays in [-1, 1].
        return max(-1.0, min(1.0, 1.0 - distance)), "cosine_similarity"
    if metric == "l2":
        if distance < 0.0:
            raise VectorError("L2 vector distance must be non-negative")
        return 2.0 / (1.0 + distance) - 1.0, "l2_relevance"
    if metric == "dot":
        similarity = 1.0 - distance
        return similarity / (1.0 + abs(similarity)), "dot_relevance"
    raise VectorError(f"Unsupported vector metric: {metric}")


def relevance_score(raw: float, mode: str) -> tuple[float, str]:
    """Map a full-text or hybrid relevance to a score in ``[0, 1)``, and name its kind."""

    if not math.isfinite(raw):
        raise VectorError(f"{mode} vector result contains a non-finite relevance score")
    if raw < 0.0:
        raise VectorError("FTS and hybrid relevance scores must be non-negative")
    return raw / (1.0 + raw), f"{mode}_relevance"


def canonical_field_type(type_name: str) -> str:
    """The stored type of a declared field: ``bool``, ``int``, ``float`` or ``str``."""

    normalized = type_name.lower()
    if "bool" in normalized:
        return "bool"
    if "int" in normalized:
        return "int"
    if "float" in normalized or "double" in normalized:
        return "float"
    return "str"


def declared_field(value: Any) -> tuple[str, str] | None:
    """Read one ``schema_fields`` entry as a name and a stored type."""

    if isinstance(value, Mapping):
        name, type_name = value.get("name"), value.get("type")
    elif isinstance(value, (tuple, list)) and value:
        name, type_name = value[0], value[1] if len(value) > 1 else None
    else:
        return None
    if not isinstance(name, str) or not name:
        return None
    return name, canonical_field_type(str(type_name or "str"))


def scan_signature(index_name: str, filters: Mapping[str, Any], fields: Sequence[str]) -> str:
    """Identify a scan, so that a cursor cannot continue a different one."""

    payload = json.dumps(
        {"index": index_name, "filters": filters, "fields": list(fields)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def encode_scan_cursor(*, signature: str, snapshot: str, position: int) -> str:
    encoded = json.dumps(
        {"signature": signature, "snapshot": snapshot, "position": position},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest().encode("ascii")
    return base64.urlsafe_b64encode(digest + b"." + encoded).decode("ascii")


def resume_scan(
    *, signature: str, cursor: str | None, snapshot: str | None
) -> tuple[int, str | None]:
    """The position and the snapshot of the next page. A new scan has no snapshot yet."""

    if cursor is None:
        if snapshot is not None:
            raise VectorError("Vector scan snapshot requires a continuation cursor")
        return 0, None
    payload = _decode_scan_cursor(cursor)
    if payload.get("signature") != signature:
        raise VectorError("Vector scan cursor does not match requested scan")
    if snapshot is None or payload.get("snapshot") != snapshot:
        raise VectorError("Vector scan cursor does not match requested snapshot")
    position = payload.get("position")
    if isinstance(position, bool) or not isinstance(position, int) or position < 0:
        raise VectorError("Invalid vector scan cursor")
    return position, snapshot


def _decode_scan_cursor(cursor: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        digest, encoded = raw.split(b".", 1)
        if hashlib.sha256(encoded).hexdigest().encode("ascii") != digest:
            raise ValueError
        payload = json.loads(encoded.decode("utf-8"))
    except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise VectorError("Invalid vector scan cursor") from exc
    if not isinstance(payload, dict):
        raise VectorError("Invalid vector scan cursor")
    return payload


def require_page_size(page_size: Any) -> None:
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size <= 0:
        raise ValueError("scan_rows page_size must be a positive integer")


__all__ = [
    "bound_index_name",
    "canonical_field_type",
    "declared_field",
    "encode_scan_cursor",
    "relevance_score",
    "require_one_batch",
    "require_page_size",
    "resume_scan",
    "scan_signature",
    "semantic_score",
    "validate_vector",
    "vector_column_for",
]
