"""Embedded SQL columns: mark columns whose text is embedded into a vector index."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from sqlalchemy.orm import MappedColumn

from stackemic.core.identity.tenancy import tenant_key_for

_INFO_KEY = "stackemic_embedded"
_SPECS_ATTRIBUTE = "__stackemic_embedded_specs__"


@dataclass(frozen=True)
class EmbeddedMarker:
    """The embedding and index a column feeds."""

    embedding: str
    index: str


@dataclass(frozen=True)
class EmbeddedIndexSpec:
    """One embedded vector index of a SQL model."""

    model: type
    index: str
    embedding: str
    columns: tuple[str, ...]
    text: Callable[[Any], str] | None
    tenant_key: str | None
    primary_key: str


def _name(label: str, value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise TypeError(f"Embedded {label} must be a non-empty, trimmed string")
    return value


def Embedded(column: Any, embedding: str, *, index: str | None = None) -> Any:
    """Mark a SQL column as input text of a vector index.

    Stackemic keeps one vector per row in the index `index` (default: the embedding name),
    embedded with the application embedding `embedding`. Columns of one index are joined in
    table order unless the model declares `__embedded__ = {"index": {"text": callable}}`.
    """

    if not isinstance(column, MappedColumn):
        raise TypeError("Embedded(...) wraps a mapped_column(...)")
    name = _name("embedding", embedding)
    index_name = _name("index", index) if index is not None else name
    column.column.info[_INFO_KEY] = EmbeddedMarker(embedding=name, index=index_name)
    return column


def embedded_index_specs(model: Any) -> tuple[EmbeddedIndexSpec, ...]:
    """Return the embedded indexes of a mapped model, in table order."""

    cached = vars(model).get(_SPECS_ATTRIBUTE) if isinstance(model, type) else None
    if cached is not None:
        return cached  # type: ignore[no-any-return]
    table = getattr(model, "__table__", None)
    if table is None:
        return ()
    by_index: dict[str, list[tuple[str, EmbeddedMarker]]] = {}
    for column in table.columns:
        marker = column.info.get(_INFO_KEY)
        if isinstance(marker, EmbeddedMarker):
            by_index.setdefault(marker.index, []).append((column.name, marker))
    specs: tuple[EmbeddedIndexSpec, ...] = ()
    if by_index:
        specs = _build_specs(model, by_index)
    if isinstance(model, type):
        setattr(model, _SPECS_ATTRIBUTE, specs)
    return specs


def _build_specs(
    model: Any, by_index: Mapping[str, list[tuple[str, EmbeddedMarker]]]
) -> tuple[EmbeddedIndexSpec, ...]:
    label = getattr(model, "__name__", str(model))
    primary_keys = [column.name for column in model.__table__.primary_key.columns]
    if len(primary_keys) != 1:
        raise TypeError(f"{label} has Embedded columns and needs exactly one primary-key column")
    options = getattr(model, "__embedded__", None) or {}
    unknown = set(options) - set(by_index)
    if unknown:
        raise TypeError(f"{label}.__embedded__ names unknown indexes: {sorted(unknown)}")
    specs = []
    for index, entries in by_index.items():
        embeddings = {marker.embedding for _, marker in entries}
        if len(embeddings) != 1:
            raise TypeError(
                f"{label} index {index!r} mixes embeddings {sorted(embeddings)}; "
                "one index uses one embedding"
            )
        index_options = dict(options.get(index) or {})
        extra = set(index_options) - {"text"}
        if extra:
            raise TypeError(f"{label}.__embedded__[{index!r}] has unknown options: {sorted(extra)}")
        text = index_options.get("text")
        if text is not None and not callable(text):
            raise TypeError(f"{label}.__embedded__[{index!r}]['text'] must be callable")
        specs.append(
            EmbeddedIndexSpec(
                model=model,
                index=index,
                embedding=embeddings.pop(),
                columns=tuple(name for name, _ in entries),
                text=text,
                tenant_key=tenant_key_for(model),
                primary_key=primary_keys[0],
            )
        )
    return tuple(specs)


def compose_text(spec: EmbeddedIndexSpec, row: Any) -> str:
    """Return the text that is embedded for one row."""

    if spec.text is not None:
        value = spec.text(row)
        if not isinstance(value, str):
            raise TypeError(f"{spec.model.__name__}.__embedded__ text must return str")
        return value
    parts = [getattr(row, name) for name in spec.columns]
    return "\n\n".join(str(part) for part in parts if part is not None)


__all__ = [
    "Embedded",
    "EmbeddedIndexSpec",
    "EmbeddedMarker",
    "compose_text",
    "embedded_index_specs",
]
