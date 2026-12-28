"""Non-SQL VectorModel: a retrieval model whose rows live in the vector backend.

VectorModel extends BaseModel for field metadata, validation, and serialization,
but its rows are stored in the vector backend of the application instead of SQL.
No SQLAlchemy ORM mapping is performed.
"""

from __future__ import annotations

import inspect
import re
import sys
from dataclasses import dataclass
from types import ModuleType
from typing import (
    Annotated,
    Any,
    ClassVar,
    Dict,
    Generic,
    List,
    Literal,
    Optional,
    TypeVar,
    get_args,
    get_origin,
)

from stackemic.core.models.base import BaseModel

_VECTOR_KEY = object()
_VECTOR_SCOPE = object()
_VECTOR_TENANT = object()
_VECTOR_REVISION = object()

# Kinds of the scalar index that serves equality and range filters on one field: "btree" for
# many distinct values or ranges, "bitmap" for few distinct values.
FILTER_INDEX_KINDS = ("btree", "bitmap")
_EmbeddingNameT = TypeVar("_EmbeddingNameT", bound=str)


@dataclass(frozen=True)
class _VectorField:
    dimensions: int


@dataclass(frozen=True)
class _EmbedField:
    name: str


class Vector:
    """Declares one vector field and its fixed persisted dimensions."""

    def __class_getitem__(cls, dimensions: Any) -> Any:
        if isinstance(dimensions, bool) or not isinstance(dimensions, int) or dimensions <= 0:
            raise TypeError("Vector dimensions must be a positive integer")
        return Annotated[List[float], _VectorField(dimensions)]


class Key:
    """Marks a field as the upsert key. Use as ``Key[str]``."""

    def __class_getitem__(cls, item: Any) -> Any:
        return Annotated[item, _VECTOR_KEY]


class Scope:
    """Marks a general reconciliation and retrieval scope field."""

    def __class_getitem__(cls, item: Any) -> Any:
        return Annotated[item, _VECTOR_SCOPE]


class Tenant:
    """Marks the field constrained by authenticated tenant context."""

    def __class_getitem__(cls, item: Any) -> Any:
        return Annotated[item, _VECTOR_TENANT]


class Revision:
    """Marks the source revision field used by reconciliation."""

    def __class_getitem__(cls, item: Any) -> Any:
        return Annotated[item, _VECTOR_REVISION]


class Embed(str, Generic[_EmbeddingNameT]):
    """Marks text for a named app-level embedding provider."""

    def __class_getitem__(cls, selector: Any) -> Any:
        values = get_args(selector) if get_origin(selector) is Literal else ()
        name = values[0] if len(values) == 1 else None
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise TypeError(
                "Embed provider name must be a non-empty string without surrounding whitespace"
            )
        return Annotated[str, _EmbedField(name)]


class VectorModelMetaError(TypeError):
    """Raised when VectorModel metadata is invalid."""


class VectorModel(BaseModel):
    """Retrieval model whose rows live in the vector backend.

    Inherits field metadata, validation, and serialization from BaseModel.
    ``Stackemic(..., vectors=...)`` selects the backend for every model of the application.
    There is no SQL migration or ORM mapping.

    Class attributes (metadata):
        __source__: Source BaseModel class name or dotted path (optional).
        __tablename__: Vector index name (supports template placeholders
            like {main}, {primary}, {primary_table}, {primary_name}).
        __source_ids__: List of field names forming the FK to the source model.
        __vector__: Provider-neutral resource metadata copied into vector specs. Its
            ``filter_indexes`` maps a scalar field to an index kind (``"btree"`` or
            ``"bitmap"``), so that a search filtered on that field reads only the rows the
            filter selects instead of every vector of the table.

    Example:
        class DocumentChunk(VectorModel):
            __tablename__ = "{main}_chunks"
            __source__ = "Document"
            chunk_id: str
            text: str
            embedding: Vector[384]
            source_id: str
    """

    __source__: Optional[str] = None
    __source_ids__: Optional[List[str]] = None
    __vector__: Optional[Dict[str, Any]] = None
    __vector_role_fields__: ClassVar[Dict[str, str]] = {}
    __vector_fields__: ClassVar[Dict[str, int]] = {}
    __embedding_name__: ClassVar[str | None] = None

    _TEMPLATE_PATTERN = re.compile(r"\{(\w+)\}")

    def __init__(self, **values: Any) -> None:
        """Hydrate a vector result row without SQLAlchemy mapping."""
        fields = getattr(type(self), "__fields__", {}) or {}
        for name, info in fields.items():
            if name in values:
                setattr(self, name, values[name])
            elif info.get("has_default", False):
                default = info.get("default")
                setattr(self, name, default() if callable(default) else default)

        for name, value in values.items():
            if name not in fields:
                setattr(self, name, value)

    @classmethod
    def __init_subclass__(cls, **kwargs: Any) -> None:
        local_annotations = dict(inspect.get_annotations(cls, eval_str=False))
        super().__init_subclass__(**kwargs)
        if cls is VectorModel:
            return
        inherited_roles: Dict[str, str] = {}
        inherited_vectors: Dict[str, int] = {}
        inherited_embedding_name: str | None = None
        for base in cls.__mro__[1:]:
            inherited_roles.update(getattr(base, "__vector_role_fields__", {}) or {})
            inherited_vectors.update(getattr(base, "__vector_fields__", {}) or {})
            candidate = getattr(base, "__embedding_name__", None)
            if isinstance(candidate, str) and candidate:
                inherited_embedding_name = candidate
        local_embedding_name = _embedding_name_from_annotations(local_annotations)
        local_roles = _roles_from_annotations(local_annotations)
        for role, field_name in local_roles.items():
            inherited = inherited_roles.get(role)
            if inherited is not None and inherited != field_name:
                raise VectorModelMetaError(
                    f"{cls.__name__} declares multiple fields for vector role '{role}'"
                )
            inherited_roles[role] = field_name
        inherited_vectors.update(_vectors_from_annotations(local_annotations))
        cls.__vector_role_fields__ = inherited_roles
        cls.__vector_fields__ = inherited_vectors
        cls.__embedding_name__ = local_embedding_name or inherited_embedding_name
        cls._validate_vector_metadata()

    @classmethod
    def _validate_vector_metadata(cls) -> None:
        cls._reject_removed_metadata()
        cls._validate_source()
        cls._validate_source_ids()
        cls._validate_embedding()
        cls._validate_distinct_roles()
        cls._validate_tablename()
        cls._validate_vector_config()

    @classmethod
    def _reject_removed_metadata(cls) -> None:
        if "__embedding__" in cls.__dict__:
            raise VectorModelMetaError(
                f"{cls.__name__}.__embedding__ has been removed. "
                "Declare the field as Vector[dimensions]."
            )
        if "__sync__" in cls.__dict__:
            raise VectorModelMetaError(
                f"{cls.__name__}.__sync__ has been removed. "
                "Use Vectors.reconcile(...) for revision synchronization."
            )

    @classmethod
    def _validate_vector_config(cls) -> None:
        config = getattr(cls, "__vector__", None)
        if config is None:
            return
        if not isinstance(config, dict):
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__ must be a dict, got {type(config).__name__}"
            )
        if "backend" in config:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['backend'] does not select a backend. "
                "Remove it, and pass the backend to Stackemic(..., vectors=...)."
            )
        allowed = {"filter_indexes", "fts", "metric"}
        unknown_config = sorted(set(config) - allowed)
        if unknown_config:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__ has unsupported keys: {unknown_config}"
            )
        metric = config.get("metric")
        if metric is not None and metric not in {"cosine", "l2", "dot"}:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['metric'] must be 'cosine', 'l2', or 'dot'"
            )
        if "filter_indexes" in config:
            cls._validate_filter_indexes(config["filter_indexes"])
        if "fts" not in config:
            return

        fts = config["fts"]
        if not isinstance(fts, dict):
            raise VectorModelMetaError(f"{cls.__name__}.__vector__['fts'] must be a dict")
        allowed = {"field", "fuzziness", "max_expansions", "index"}
        unknown = sorted(set(fts) - allowed)
        if unknown:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['fts'] has unsupported keys: {unknown}"
            )
        field_name = fts.get("field")
        if not isinstance(field_name, str) or not field_name:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['fts'] must include a non-empty 'field'"
            )
        fields = getattr(cls, "__fields__", {}) or {}
        if field_name not in fields:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['fts']['field'] must name a declared "
                f"model field, got {field_name!r}"
            )
        field_type = fields[field_name].get("python_type")
        if field_type is not str:
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['fts']['field'] must name a string field"
            )
        fuzziness = fts.get("fuzziness")
        if fuzziness is not None and (type(fuzziness) is not int or fuzziness not in {1, 2}):
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['fts']['fuzziness'] must be 1 or 2"
            )
        max_expansions = fts.get("max_expansions")
        if max_expansions is not None and (type(max_expansions) is not int or max_expansions <= 0):
            raise VectorModelMetaError(
                f"{cls.__name__}.__vector__['fts']['max_expansions'] must be a positive integer"
            )
        index = fts.get("index")
        if index is not None and not isinstance(index, dict):
            raise VectorModelMetaError(f"{cls.__name__}.__vector__['fts']['index'] must be a dict")
        if fuzziness is not None and isinstance(index, dict) and index.get("stem") is True:
            raise VectorModelMetaError(
                f"{cls.__name__} fuzzy search requires __vector__['fts']['index']['stem'] = False"
            )

    @classmethod
    def _validate_filter_indexes(cls, filter_indexes: Any) -> None:
        label = f"{cls.__name__}.__vector__['filter_indexes']"
        if not isinstance(filter_indexes, dict) or not filter_indexes:
            raise VectorModelMetaError(
                f"{label} must be a non-empty dict of field name to index kind"
            )
        fields = getattr(cls, "__fields__", {}) or {}
        for field_name, kind in filter_indexes.items():
            if kind not in FILTER_INDEX_KINDS:
                raise VectorModelMetaError(
                    f"{label}[{field_name!r}] must be 'btree' or 'bitmap', got {kind!r}"
                )
            if field_name not in fields:
                raise VectorModelMetaError(
                    f"{label} must name a declared model field, got {field_name!r}"
                )
            if fields[field_name].get("python_type") not in (str, int, float, bool):
                raise VectorModelMetaError(f"{label} must name a scalar field, got {field_name!r}")

    @classmethod
    def _validate_source(cls) -> None:
        source = getattr(cls, "__source__", None)
        if source is None:
            return
        if not isinstance(source, str):
            raise VectorModelMetaError(
                f"{cls.__name__}.__source__ must be a string (source model "
                f"name or dotted path), got {type(source).__name__}"
            )
        if not source.strip():
            raise VectorModelMetaError(f"{cls.__name__}.__source__ must not be empty when set")
        source_ids = getattr(cls, "__source_ids__", None)
        if source_ids is None:
            raise VectorModelMetaError(
                f"{cls.__name__} declares __source__ but not __source_ids__. "
                f"Set __source_ids__ to the FK fields referencing {source}."
            )

    @classmethod
    def _validate_source_ids(cls) -> None:
        source_ids = getattr(cls, "__source_ids__", None)
        if source_ids is None:
            return
        source = getattr(cls, "__source__", None)
        if source is None:
            raise VectorModelMetaError(
                f"{cls.__name__} declares __source_ids__ but not __source__. "
                f"Set __source__ to the source model name."
            )
        if not isinstance(source_ids, list):
            raise VectorModelMetaError(
                f"{cls.__name__}.__source_ids__ must be a list of field name "
                f"strings, got {type(source_ids).__name__}"
            )
        if not source_ids:
            raise VectorModelMetaError(f"{cls.__name__}.__source_ids__ must not be empty")
        for i, fid in enumerate(source_ids):
            if not isinstance(fid, str) or not fid.strip():
                raise VectorModelMetaError(
                    f"{cls.__name__}.__source_ids__[{i}] must be a non-empty "
                    f"field name string, got {fid!r}"
                )

    @classmethod
    def _validate_embedding(cls) -> None:
        vector_fields = cls._get_vector_fields()
        if len(vector_fields) != 1:
            raise VectorModelMetaError(
                f"{cls.__name__} must declare exactly one Vector[dimensions] field"
            )

    @classmethod
    def _validate_distinct_roles(cls) -> None:
        roles = cls._get_role_fields()
        fields = list(roles.values())
        if len(fields) != len(set(fields)):
            raise VectorModelMetaError(
                f"{cls.__name__} vector role annotations must use distinct fields"
            )

    _TABLENAME_PLACEHOLDERS = frozenset(
        {
            "main",
            "primary",
            "primary_table",
            "primary_name",
        }
    )

    @classmethod
    def _validate_tablename(cls) -> None:
        tablename = getattr(cls, "__tablename__", None)
        if not isinstance(tablename, str) or not tablename.strip():
            raise VectorModelMetaError(f"{cls.__name__} must declare a non-empty __tablename__")
        for match in cls._TEMPLATE_PATTERN.finditer(tablename):
            key = match.group(1)
            if key not in cls._TABLENAME_PLACEHOLDERS:
                raise VectorModelMetaError(
                    f"{cls.__name__}.__tablename__ contains unknown template "
                    f"placeholder '{{{key}}}'. Supported: "
                    f"{sorted(cls._TABLENAME_PLACEHOLDERS)}."
                )

    @classmethod
    def resolve_tablename(cls, **context: Any) -> str:
        """Resolve __tablename__ template placeholders against source context.

        Supports placeholders: {main}, {primary}, {primary_table}, {primary_name}.

        Args:
            **context: Resolution context. Typically includes the source
                model's table name as ``main`` or ``primary``.

        Returns:
            Resolved table name string.

        Raises:
            VectorModelMetaError: If __tablename__ is not set or a placeholder
                is unresolved.

        Example:
            ``__tablename__ = "{main}_chunks"`` resolves to ``"documents_chunks"``
            when ``context={"main": "documents"}``.
        """
        tablename = getattr(cls, "__tablename__", None)
        if not isinstance(tablename, str):
            raise VectorModelMetaError(f"{cls.__name__} has no __tablename__ to resolve")

        T_ALIASES = {
            "main": "main",
            "primary": "main",
            "primary_table": "main",
            "primary_name": "main_name",
        }

        def _resolve(match: re.Match) -> str:
            key = match.group(1)
            if key in context:
                return str(context[key])
            alias_key = T_ALIASES.get(key)
            if alias_key and alias_key in context:
                return str(context[alias_key])
            raise VectorModelMetaError(
                f"{cls.__name__}.__tablename__ contains unknown template "
                f"placeholder '{{{key}}}'. Provide '{key}' in resolution context."
            )

        return cls._TEMPLATE_PATTERN.sub(_resolve, tablename)

    @classmethod
    def get_source_name(cls) -> Optional[str]:
        """Return the source model name, or None if not configured."""
        source = getattr(cls, "__source__", None)
        if isinstance(source, str):
            return source
        return None

    @classmethod
    def get_embedding_field(cls) -> str:
        """Return the embedding field name."""
        fields = cls._get_vector_fields()
        return next(iter(fields), "")

    @classmethod
    def get_embedding_dimension(cls) -> int:
        """Return the embedding vector dimension."""
        fields = cls._get_vector_fields()
        return next(iter(fields.values()), 0)

    @classmethod
    def get_embedding_name(cls) -> str | None:
        """Return provider selected by ``Embed[Literal[name]]``."""
        name = getattr(cls, "__embedding_name__", None)
        return name if isinstance(name, str) and name else None

    @classmethod
    def get_source_ids(cls) -> List[str]:
        """Return the list of source ID field names."""
        ids = getattr(cls, "__source_ids__", None)
        if ids is None:
            return []
        if isinstance(ids, list):
            return list(ids)
        return []

    @classmethod
    def _get_role_fields(cls) -> Dict[str, str]:
        """Infer vector role fields from annotated model fields.

        Returns:
            Dict with model role keys mapped to field names.
            mapped to the corresponding field name when the annotation carries
            a role marker. Empty dict when no role markers are found.
        """
        cached = getattr(cls, "__vector_role_fields__", None)
        if isinstance(cached, dict):
            return dict(cached)
        roles: Dict[str, str] = {}
        for name, raw in cls._all_annotations().items():
            if isinstance(raw, str):
                r = raw.strip()
                if r.startswith("Key") or r.startswith("Key["):
                    roles["upsert_key"] = name
                elif r.startswith("Tenant") or r.startswith("Tenant["):
                    roles["tenant_key"] = name
                elif r.startswith("Scope") or r.startswith("Scope["):
                    roles["scope_key"] = name
                elif r.startswith("Revision") or r.startswith("Revision["):
                    roles["revision_key"] = name
                elif re.search(r"\bEmbed\s*\[", r):
                    roles["text_field"] = name
            else:
                for meta in _annotation_metadata(raw):
                    if meta is _VECTOR_KEY:
                        roles["upsert_key"] = name
                    elif meta is _VECTOR_TENANT:
                        roles["tenant_key"] = name
                    elif meta is _VECTOR_SCOPE:
                        roles["scope_key"] = name
                    elif meta is _VECTOR_REVISION:
                        roles["revision_key"] = name
                    elif isinstance(meta, _EmbedField):
                        roles["text_field"] = name
        return roles

    @classmethod
    def _all_annotations(cls) -> Dict[str, Any]:
        annotations: Dict[str, Any] = {}
        for base in reversed(cls.__mro__):
            if issubclass(base, VectorModel):
                annotations.update(base.__dict__.get("__annotations__", {}))
        return annotations

    @classmethod
    def _get_vector_fields(cls) -> Dict[str, int]:
        cached = getattr(cls, "__vector_fields__", None)
        if isinstance(cached, dict):
            return dict(cached)
        fields: Dict[str, int] = {}
        for name, raw in cls._all_annotations().items():
            if isinstance(raw, str):
                match = re.search(r"\bVector\[(\d+)\]", raw)
                if match is not None:
                    fields[name] = int(match.group(1))
                continue
            for meta in _annotation_metadata(raw):
                if isinstance(meta, _VectorField):
                    fields[name] = meta.dimensions
        return fields

    @classmethod
    def get_vector_spec(cls) -> Dict[str, Any]:
        """Return a serializable resource spec from vector metadata."""
        roles = cls._get_role_fields()
        spec: Dict[str, Any] = {}
        if "upsert_key" in roles:
            spec["upsert_key"] = roles["upsert_key"]
        if "tenant_key" in roles:
            spec["tenant_key"] = roles["tenant_key"]
        if "scope_key" in roles:
            spec["scope_key"] = roles["scope_key"]
        if "revision_key" in roles:
            spec["revision_key"] = roles["revision_key"]
        if "text_field" in roles:
            spec["text_field"] = roles["text_field"]

        vector_config = getattr(cls, "__vector__", None)
        if isinstance(vector_config, dict):
            spec.update(vector_config)

        source = cls.get_source_name()
        if source:
            spec["source"] = source

        tablename = getattr(cls, "__tablename__", None)
        if isinstance(tablename, str):
            spec["tablename"] = tablename

        embedding = {
            "field": cls.get_embedding_field(),
            "dimension": cls.get_embedding_dimension(),
        }
        embedding_name = cls.get_embedding_name()
        if embedding_name is not None:
            embedding["name"] = embedding_name
        spec["embedding"] = embedding

        source_ids = cls.get_source_ids()
        if source_ids:
            spec["source_ids"] = list(source_ids)

        return spec

    @classmethod
    def _is_concrete_mapped_model(cls) -> bool:
        """VectorModel is never mapped to SQL."""
        return False


def find_vector_model(
    name: str, *, qualified_name: str = "", handler: Any = None
) -> type[VectorModel] | None:
    """Find the loaded vector model that a graph record names.

    ``qualified_name`` is ``module.qualname``. It keeps apart two models of one class name;
    a record without it matches the class name alone.
    """

    # Imports can update ``sys.modules`` from another thread during the search, so read an
    # atomic copy of it.
    namespaces = [
        getattr(handler, "__globals__", {}),
        *(vars(module) for module in sys.modules.copy().values() if isinstance(module, ModuleType)),
    ]
    for namespace in namespaces:
        candidate = namespace.get(name)
        if (
            isinstance(candidate, type)
            and issubclass(candidate, VectorModel)
            and candidate is not VectorModel
            and qualified_name in {"", f"{candidate.__module__}.{candidate.__qualname__}"}
        ):
            return candidate
    return None


__all__ = [
    "Embed",
    "Key",
    "Revision",
    "Scope",
    "Tenant",
    "Vector",
    "VectorModel",
    "VectorModelMetaError",
]


def _annotation_metadata(annotation: Any) -> List[Any]:
    metadata: List[Any] = []
    if get_origin(annotation) is Annotated:
        arguments = get_args(annotation)
        metadata.extend(arguments[1:])
        metadata.extend(_annotation_metadata(arguments[0]))
        return metadata
    for argument in get_args(annotation):
        metadata.extend(_annotation_metadata(argument))
    return metadata


def _roles_from_annotations(annotations: Dict[str, Any]) -> Dict[str, str]:
    roles: Dict[str, str] = {}

    def assign(role: str, field_name: str) -> None:
        existing = roles.get(role)
        if existing is not None and existing != field_name:
            raise VectorModelMetaError(
                f"Multiple fields declare vector role '{role}': '{existing}' and '{field_name}'"
            )
        roles[role] = field_name

    for name, annotation in annotations.items():
        if isinstance(annotation, str):
            value = annotation.strip()
            if re.search(r"\bKey\s*\[", value):
                assign("upsert_key", name)
            if re.search(r"\bTenant\s*\[", value):
                assign("tenant_key", name)
            if re.search(r"\bScope\s*\[", value):
                assign("scope_key", name)
            if re.search(r"\bRevision\s*\[", value):
                assign("revision_key", name)
            if re.search(r"\bEmbed\s*\[", value):
                assign("text_field", name)
            continue
        for meta in _annotation_metadata(annotation):
            if meta is _VECTOR_KEY:
                assign("upsert_key", name)
            elif meta is _VECTOR_TENANT:
                assign("tenant_key", name)
            elif meta is _VECTOR_SCOPE:
                assign("scope_key", name)
            elif meta is _VECTOR_REVISION:
                assign("revision_key", name)
            elif isinstance(meta, _EmbedField):
                assign("text_field", name)
    return roles


def _embedding_name_from_annotations(annotations: Dict[str, Any]) -> str | None:
    selected: str | None = None
    selected_field: str | None = None
    pattern = re.compile(r"\bEmbed\s*\[\s*(?:typing\.)?Literal\s*\[\s*(['\"])(.*?)\1\s*\]\s*\]")

    for field_name, annotation in annotations.items():
        name: str | None = None
        if isinstance(annotation, str):
            value = annotation.strip()
            if not re.search(r"\bEmbed\b", value):
                continue
            match = pattern.search(value)
            if match is None:
                raise VectorModelMetaError(
                    f'{field_name} must select an embedding provider with Embed[Literal["name"]]'
                )
            name = match.group(2).strip()
        else:
            if annotation is Embed:
                raise VectorModelMetaError(
                    f'{field_name} must select an embedding provider with Embed[Literal["name"]]'
                )
            for meta in _annotation_metadata(annotation):
                if isinstance(meta, _EmbedField):
                    name = meta.name
                    break
            if name is None:
                continue
        if not name:
            raise VectorModelMetaError("Embed provider name must be a non-empty string")
        if selected is not None and selected_field != field_name:
            raise VectorModelMetaError(
                f"Multiple fields declare vector role 'text_field': "
                f"'{selected_field}' and '{field_name}'"
            )
        selected = name
        selected_field = field_name
    return selected


def _vectors_from_annotations(annotations: Dict[str, Any]) -> Dict[str, int]:
    fields: Dict[str, int] = {}
    for name, annotation in annotations.items():
        if isinstance(annotation, str):
            match = re.search(r"\bVector\[(\d+)\]", annotation)
            if match is not None:
                fields[name] = int(match.group(1))
            continue
        for meta in _annotation_metadata(annotation):
            if isinstance(meta, _VectorField):
                fields[name] = meta.dimensions
    return fields
