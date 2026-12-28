from __future__ import annotations

from typing import Any, Dict, List, Optional, Type

import pyarrow as pa  # type: ignore[import-untyped]  # pyarrow ships no type stubs
from stackemic.vectors.model import VectorModel

_SQL_LIFECYCLE_FIELDS = {"created_at", "updated_at"}


class VectorSchema:
    """LanceDB schema derived from a VectorModel subclass.

    Attributes:
        source_field: Name of the text field whose content is embedded.
        dimensions: Dimensionality of the embedding vector.
        vector_column: Name of the column storing the embedding vector.
        table_name: Resolved LanceDB table name.
    """

    def __init__(self, model_cls: Type[VectorModel], **context: Any) -> None:
        self._model_cls = model_cls
        roles = model_cls._get_role_fields()
        self.source_field = str(roles.get("text_field") or model_cls.get_embedding_field())
        self.dimensions = model_cls.get_embedding_dimension()
        self.vector_column = model_cls.get_embedding_field()

        tablename: Optional[str] = getattr(model_cls, "__tablename__", None)
        self.table_name: str
        if tablename:
            self.table_name = model_cls.resolve_tablename(**context)
        else:
            self.table_name = model_cls.__name__.lower()

    def field_names(self) -> List[str]:
        fields: Any = getattr(self._model_cls, "__fields__", {}) or {}
        local_annotations: Dict[str, Any] = getattr(self._model_cls, "__annotations__", {}) or {}
        return [
            name
            for name in fields
            if name not in _SQL_LIFECYCLE_FIELDS or name in local_annotations
        ]

    def arrow_fields(self) -> List[pa.Field]:
        """Return declared non-vector fields as PyArrow schema fields."""
        fields: Any = getattr(self._model_cls, "__fields__", {}) or {}
        result: List[pa.Field] = []
        for name in self.field_names():
            if name in {"id", self.vector_column}:
                continue
            info = fields.get(name, {}) or {}
            result.append(pa.field(name, _arrow_type_for_python(info.get("python_type"))))
        return result

    def serialize(self, instance: VectorModel) -> Dict[str, Any]:
        """Serialize model field values for LanceDB upsert."""
        payload: Dict[str, Any] = {}
        fields: Any = getattr(self._model_cls, "__fields__", {}) or {}
        instance_values = getattr(instance, "__dict__", {}) or {}
        for name in self.field_names():
            if name not in instance_values:
                continue
            raw = instance_values[name]
            if raw is not None:
                field = fields.get(name, {}) or {}
                if field.get("has_default", False) and raw is field.get("default"):
                    continue
                payload[name] = raw
        return payload


def vector_schema_for(model_cls: Type[VectorModel], **context: Any) -> VectorSchema:
    """Build a VectorSchema from a VectorModel subclass.

    Args:
        model_cls: A VectorModel subclass with a ``Vector[dimensions]`` field.
        **context: Table name template resolution context.

    Returns:
        VectorSchema with source_field, dimensions, vector_column,
        table_name, and field_names.
    """
    return VectorSchema(model_cls, **context)


def _arrow_type_for_python(value: Any) -> pa.DataType:
    if value is str:
        return pa.string()
    if value is int:
        return pa.int64()
    if value is float:
        return pa.float64()
    if value is bool:
        return pa.bool_()
    return pa.string()


__all__ = [
    "VectorSchema",
    "vector_schema_for",
]
