"""
SQLAlchemy mapping utilities for Stackemic models.

Provides a registry-backed mapper and helpers for auto-mapping BaseModel
classes into SQLAlchemy declarative tables.
"""

from __future__ import annotations

import hashlib
import inspect
import re
import sys
import uuid
import warnings
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import (
    Any,
    Dict,
    Iterable,
    Optional,
    Tuple,
    cast,
    get_origin,
    get_type_hints,
)

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    ColumnDefault,
    Constraint,
    Date,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    event,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy import inspect as orm_inspect
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import MappedColumn, RelationshipProperty, registry
from sqlalchemy.orm import relationship as sqlalchemy_relationship
from sqlalchemy.types import NullType

from stackemic.core.contracts.field_defaults import plain_field_default
from stackemic.core.contracts.typing import unwrap_optional_annotation

from .column_types import UUIDType

mapper_registry = registry()
metadata = mapper_registry.metadata
_CLASS_REGISTRY_ATTR = "__stackemic_mapper_registry__"
_MODEL_CLASSES: weakref.WeakValueDictionary[tuple[str, str], type[Any]] = (
    weakref.WeakValueDictionary()
)
# Each live model class with the source file that defines it.
_LIVE_MODEL_CLASSES: weakref.WeakKeyDictionary[type, str | None] = weakref.WeakKeyDictionary()
_MISSING: Any = object()


@dataclass(frozen=True)
class RelationshipDefinition:
    argument: Any
    options: dict[str, Any]

    @classmethod
    def capture(cls, declaration: RelationshipProperty[Any]) -> RelationshipDefinition:
        init_args = declaration._init_args
        options: dict[str, Any] = {
            "uselist": declaration.uselist,
            "collection_class": declaration.collection_class,
            "back_populates": declaration.back_populates,
            "backref": declaration.backref,
            "overlaps": ",".join(declaration._overlaps) or None,
            "post_update": declaration.post_update,
            "cascade": ",".join(sorted(declaration.cascade)),
            "viewonly": declaration.viewonly,
            "lazy": declaration.lazy,
            "passive_deletes": declaration.passive_deletes,
            "passive_updates": declaration.passive_updates,
            "active_history": declaration.active_history,
            "enable_typechecks": declaration.enable_typechecks,
            "join_depth": declaration.join_depth,
            "comparator_factory": declaration.comparator_factory,
            "single_parent": declaration.single_parent,
            "innerjoin": declaration.innerjoin,
            "distinct_target_key": declaration.distinct_target_key,
            "load_on_pending": declaration.load_on_pending,
            "query_class": declaration.query_class,
            "info": dict(declaration.info),
            "omit_join": declaration.omit_join,
            "sync_backref": declaration.sync_backref,
        }
        for name in (
            "secondary",
            "primaryjoin",
            "secondaryjoin",
            "order_by",
            "foreign_keys",
            "remote_side",
        ):
            value = getattr(init_args, name).argument
            if value is not None:
                options[name] = value
        return cls(
            argument=declaration.argument,
            options={name: value for name, value in options.items() if value is not None},
        )

    def build(self) -> RelationshipProperty[Any]:
        return sqlalchemy_relationship(self.argument, **self.options)


def relationship_declarations(cls: type) -> dict[str, RelationshipDefinition]:
    declarations: dict[str, RelationshipDefinition] = {}
    existing = cls.__dict__.get("__relationships__", {})
    if isinstance(existing, Mapping):
        declarations.update(
            {
                str(name): value
                for name, value in existing.items()
                if isinstance(value, RelationshipDefinition)
            }
        )
    declarations.update(
        {
            name: RelationshipDefinition.capture(value)
            for name, value in cls.__dict__.items()
            if isinstance(value, RelationshipProperty)
        }
    )
    return declarations


def resolve_model_annotations(
    cls: type,
    *,
    relationships: Mapping[str, RelationshipDefinition],
) -> dict[str, Any]:
    original_annotations: list[tuple[type[Any], Mapping[str, Any]]] = []
    for base_cls in cls.__mro__:
        annotations = base_cls.__dict__.get("__annotations__")
        if not isinstance(annotations, Mapping):
            # Python 3.14 stores dynamically assigned class annotations in its
            # annotation cache instead of exposing a writable __annotations__ dict.
            annotations = base_cls.__dict__.get("__annotations_cache__")
        if not isinstance(annotations, Mapping):
            continue
        base_relationships = base_cls.__dict__.get("__relationships__", {})
        relationship_names = (
            set(base_relationships) if isinstance(base_relationships, Mapping) else set()
        )
        if base_cls is cls:
            relationship_names.update(relationships)
        if not relationship_names.intersection(annotations):
            continue
        original_annotations.append((base_cls, annotations))
        base_cls.__annotations__ = {
            name: annotation
            for name, annotation in annotations.items()
            if name not in relationship_names
        }
    try:
        return dict(get_type_hints(cls))
    finally:
        for base_cls, annotations in original_annotations:
            base_cls.__annotations__ = dict(annotations)


def local_annotations(cls: type) -> Mapping[str, Any]:
    """The annotations that the body of ``cls`` declares."""
    annotations = cls.__dict__.get("__annotations__")
    if not isinstance(annotations, Mapping):
        # Python 3.14 keeps evaluated annotations in a cache of the class.
        annotations = cls.__dict__.get("__annotations_cache__")
    return annotations if isinstance(annotations, Mapping) else {}


def declared_field(cls: type, field_name: str) -> tuple[int, Any]:
    """The depth in the MRO of the nearest declaration of a field, and its class value.

    A bare annotation has the value ``None``: it hides the column of a farther base.
    """
    for depth, owner in enumerate(cls.__mro__):
        if field_name in owner.__dict__ or field_name in local_annotations(owner):
            return depth, owner.__dict__.get(field_name)
    return len(cls.__mro__), None


def generated_id_default(field_name: str, base_type: Any) -> Callable[[], Any] | None:
    """The generator of an ``id`` that is declared by its type only.

    The database numbers an integer id. A text id has no generator, because it is
    often a value that the application chooses.
    """
    return _new_uuid if field_name == "id" and base_type is uuid.UUID else None


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def _declared_column(field_attr: Any) -> Column | None:
    if isinstance(field_attr, Column):
        return field_attr
    column = getattr(field_attr, "column", None)
    if isinstance(column, Column):
        return column
    return None


def _complete_mapped_column(
    declaration: Any,
    column: Column,
    annotation: Any,
    field_name: str,
    enums: Dict[str, Iterable[Any]],
) -> None:
    """Take what ``mapped_column(...)`` leaves open from the annotation, as SQLAlchemy does.

    A plain ``Column(...)`` states its complete definition and stays as it is.
    """

    if not isinstance(declaration, MappedColumn):
        return
    base_type, nullable = unwrap_optional(annotation)
    if not declaration._has_nullable and not column.primary_key:
        column.nullable = nullable
    if isinstance(column.type, NullType) and not column.foreign_keys:
        column.type = type_to_sqla(base_type, field_name, enums)


@dataclass(frozen=True)
class _InheritedField:
    """The nearest declaration of a field that a model class does not annotate itself."""

    column: Column | None  # From the table of a mapped parent.
    declaration: Any  # The class attribute beside the annotation of an unmapped base.
    value: Any  # A plain value that a class before the declaration assigns.


def _inherited_field(cls: type, field_name: str) -> _InheritedField:
    value = _MISSING
    for owner in cls.__mro__:
        table = owner.__dict__.get("__table__")
        if table is not None and field_name in table.c:
            return _InheritedField(table.c[field_name], None, value)
        attribute = owner.__dict__.get(field_name, _MISSING)
        if _declared_column(attribute) is not None or field_name in inspect.get_annotations(owner):
            declaration = None if attribute is _MISSING else attribute
            return _InheritedField(None, declaration, value)
        if value is _MISSING:
            value = attribute
    return _InheritedField(None, None, value)


def _declaring_class(cls: type, field_name: str) -> type | None:
    """The user class nearest to ``cls`` that declares ``field_name``."""

    for owner in cls.__mro__:
        framework = owner.__module__.startswith("stackemic.core.models.")
        if not framework and field_name in inspect.get_annotations(owner):
            return owner
    return None


def _declares_own_key(
    cls: type, annotations: Mapping[str, Any], mapped_columns: Mapping[str, Column]
) -> bool:
    """Whether another key of ``cls`` replaces ``id``.

    It does when no user class declares ``id``, or when a subclass of that class declares the
    key. An unrelated mixin adds its key to a declared ``id``, as one composite key.
    """

    id_owner = _declaring_class(cls, "id")
    for field_name in annotations:
        if field_name == "id" or field_name.startswith("_"):
            continue
        declared_here = field_name in inspect.get_annotations(cls)
        if not declared_here and cls.__dict__.get(field_name, _MISSING) is None:
            continue
        inherited = _inherited_field(cls, field_name)
        column = mapped_columns.get(field_name, _declared_column(inherited.declaration))
        if column is None:
            column = inherited.column
        if column is None or not column.primary_key:
            continue
        owner = _declaring_class(cls, field_name)
        if owner is None or owner is id_owner:
            continue
        if id_owner is None or issubclass(owner, id_owner):
            return True
    return False


def _apply_field_defaults(target: Any, args: Any, kwargs: dict[str, Any]) -> None:
    for field_name, default in type(target).__field_defaults__.items():
        kwargs.setdefault(field_name, default)


def _map_class(
    registry_obj: registry,
    cls: type,
    table: Any,
    relationships: Mapping[str, RelationshipDefinition],
) -> None:
    # Disposing a registry drops class instrumentation and its listeners, so
    # every mapping, including a remap, registers the constructor defaults.
    registry_obj.map_imperatively(
        cls,
        table,
        properties={name: relationship.build() for name, relationship in relationships.items()},
    )
    event.listen(cls, "init", _apply_field_defaults)
    if _chosen_keys(table):
        event.listen(cls, "before_insert", _require_chosen_keys)


def _chosen_keys(table: Any) -> list[Column]:
    """The text and UUID keys that only the application can fill."""
    return [
        column
        for column in table.primary_key.columns
        if isinstance(column.type, (String, UUIDType, Uuid))
        and column.default is None
        and column.server_default is None
        and not column.foreign_keys
    ]


def _require_chosen_keys(mapper: Any, _connection: Any, target: Any) -> None:
    for column in _chosen_keys(mapper.local_table):
        name = mapper.get_property_by_column(column).key
        if getattr(target, name) is None:
            model = type(target).__name__
            raise ValueError(
                f"{model}.{name} has no value, and nothing generates it. Set {name} before you "
                "save, or declare a default: mapped_column(..., primary_key=True, default=...)."
            )


def _copy_column(column: Column, field_name: str) -> Column:
    copied = column._copy()
    copied.name = copied.name or field_name
    copied.key = copied.key or field_name
    # A mapped table replaced the ``unique`` flag of its column with a named constraint.
    name = f"uq_{column.table.name}_{column.name}" if column.table is not None else None
    if name and any(constraint.name == name for constraint in column.table.constraints):
        copied.unique = True
    # SQLAlchemy leaves out a foreign key that a table already turned into a constraint.
    if not copied.foreign_keys:
        for key in column.foreign_keys:
            if key.constraint is not None and len(key.constraint.columns) == 1:
                inherited = key._copy()
                inherited.name = None  # The new table names its own constraint.
                copied.append_foreign_key(inherited)
    return copied


def _user_stacklevel() -> int:
    """The ``warnings.warn`` stacklevel, from the calling function, of the first user frame."""

    level = 1
    frame = sys._getframe(1)
    while frame.f_back is not None and frame.f_globals.get("__name__", "").startswith("stackemic."):
        frame = frame.f_back
        level += 1
    return level


def _possible_table_owners() -> tuple[tuple[type, str | None], ...]:
    """Each live model with the file that defines it."""

    return tuple(_LIVE_MODEL_CLASSES.items())


def _warn_shared_table(cls: type, table: Any) -> None:
    """Warn when an unrelated model already owns ``table``: their columns are merged."""

    name = table.name
    # A reload defines the same class again, and a subclass can share its parent table.
    # One file can have two module names: ``__main__``, or the name of a dynamic import.
    family = {(item.__module__, item.__qualname__) for item in cls.__mro__}
    files = {
        (file, item.__qualname__)
        for item in cls.__mro__
        if (file := _LIVE_MODEL_CLASSES.get(item)) is not None
    }
    for owner, owner_file in _possible_table_owners():
        owned = owner.__dict__.get("__table__")
        if table is not owned or issubclass(owner, cls):
            continue
        if (owner.__module__, owner.__qualname__) in family:
            continue
        if (owner_file, owner.__qualname__) in files:
            continue
        warnings.warn(
            f"{cls.__name__} uses the table {name!r}, which {owner.__module__}."
            f"{owner.__qualname__} already owns. "
            "Both models now share one table with the columns of both. "
            f"Set another __tablename__ on {cls.__name__}.",
            UserWarning,
            stacklevel=_user_stacklevel(),
        )
        return


def _relationship_target_class(
    cls: type,
    declaration: RelationshipDefinition,
) -> type[Any] | None:
    argument = declaration.argument
    if isinstance(argument, type):
        return argument
    if not isinstance(argument, str):
        return None
    target_name = argument.rsplit(".", 1)[-1]
    return _MODEL_CLASSES.get((cls.__module__, target_name))


def _merge_mapper_registries(registries: set[registry]) -> registry:
    mapped_specs: list[tuple[type[Any], Any, dict[str, RelationshipDefinition]]] = []
    for registry_obj in registries:
        for mapper in tuple(registry_obj.mappers):
            mapper_class = mapper.class_
            declarations = relationship_declarations(mapper_class)
            setattr(mapper_class, "__relationships__", declarations)
            mapped_specs.append((mapper_class, mapper.local_table, declarations))
    for registry_obj in registries:
        registry_obj.dispose()

    merged_registry = registry(metadata=metadata)
    for mapper_class, mapper_table, relationships in mapped_specs:
        _map_class(merged_registry, mapper_class, mapper_table, relationships)
        setattr(mapper_class, _CLASS_REGISTRY_ATTR, merged_registry)
        setattr(mapper_class, "__table__", mapper_table)
    return merged_registry


def _get_class_registry(
    cls: type,
    relationships: Mapping[str, RelationshipDefinition],
) -> registry:
    _MODEL_CLASSES[(cls.__module__, cls.__name__)] = cls
    _LIVE_MODEL_CLASSES[cls] = getattr(sys.modules.get(cls.__module__), "__file__", None)
    registry_obj = getattr(cls, _CLASS_REGISTRY_ATTR, None)
    related_registries = {
        target_registry
        for declaration in relationships.values()
        if (target := _relationship_target_class(cls, declaration)) is not None
        if isinstance(
            target_registry := getattr(target, _CLASS_REGISTRY_ATTR, None),
            registry,
        )
    }
    if isinstance(registry_obj, registry):
        related_registries.add(registry_obj)
    if len(related_registries) > 1:
        return _merge_mapper_registries(related_registries)
    if related_registries:
        registry_obj = next(iter(related_registries))
    elif not isinstance(registry_obj, registry):
        registry_obj = registry(metadata=metadata)
    setattr(cls, _CLASS_REGISTRY_ATTR, registry_obj)
    return registry_obj


def unwrap_optional(type_hint: Any) -> Tuple[Any, bool]:
    return unwrap_optional_annotation(type_hint)


def enum_values(enums: Dict[str, Iterable[Any]], field_name: str) -> Optional[list[str]]:
    if not enums:
        return None
    values = enums.get(field_name)
    if not values:
        return None
    resolved: list[str] = []
    for entry in values:
        if isinstance(entry, str):
            resolved.append(entry)
        elif isinstance(entry, dict):
            resolved.extend(entry.keys())
    return resolved or None


class ModelEnum(SAEnum):
    """The column type of an ``__enums__`` field: writes are checked, and filters are not.

    A stored value outside the list makes each later read of its row fail, so every insert and
    update refuses it, also in bulk. A filter with such a value finds no row.
    """

    cache_ok = True

    def __init__(self, *values: Any, **options: Any) -> None:
        super().__init__(*values, **{"validate_strings": True, **options})

    def coerce_compared_value(self, op: Any, value: Any) -> Any:
        compared = super().coerce_compared_value(op, value)
        if compared is self and self.validate_strings:
            compared = self.copy()
            compared.validate_strings = False
        return compared


def _check_enum_field_type(type_hint: Any, field_name: str) -> None:
    base, _ = unwrap_optional(type_hint)
    base = getattr(base, "__supertype__", base)
    if isinstance(base, type) and base not in (Any, object) and not issubclass(base, str):
        raise TypeError(
            f"The field {field_name!r} has the type {base.__name__}, but __enums__ values are "
            "strings. Give the field the type str or a StrEnum, or remove it from __enums__."
        )


def type_to_sqla(type_hint: Any, field_name: str, enums: Dict[str, Iterable[Any]]) -> Any:
    # Enum support
    enum_vals = enum_values(enums, field_name)
    if enum_vals:
        _check_enum_field_type(type_hint, field_name)
        return ModelEnum(*enum_vals, name=f"{field_name}_enum")

    base, _ = unwrap_optional(type_hint)
    origin = get_origin(base)

    # typing.NewType support
    supertype = getattr(base, "__supertype__", None)
    if supertype is not None:
        return type_to_sqla(supertype, field_name, enums)

    # typing.Literal support (fallback to String)
    try:
        from typing import Literal as _Literal

        if origin is _Literal:
            return String(255)
    except Exception:
        pass
    try:
        import datetime as _dt

        if base is _dt.datetime:
            return DateTime()
        if base is _dt.date:
            return Date()
        if base is _dt.time:
            return Time()
    except Exception:
        pass

    if base in (str,):
        return String(255)
    if base in (int,):
        return Integer()
    if base in (float,):
        return Float()
    if base in (bool,):
        return Boolean()
    if base in (dict, list, set, tuple) or origin in (dict, list, set, tuple):
        return JSON()
    if base in (bytes, bytearray, memoryview):
        return LargeBinary()
    try:
        import decimal as _decimal

        if base is _decimal.Decimal:
            return Numeric()
    except Exception:
        pass
    if base is uuid.UUID:
        return UUIDType()
    return Text()


def _remap_all_registry_mappers(
    registry_obj: registry,
    remap_cls: type,
    remap_table: Any,
    remap_relationships: Mapping[str, RelationshipDefinition],
) -> None:
    mapped_specs: list[tuple[type[Any], Any, dict[str, RelationshipDefinition]]] = []
    for mapper in registry_obj.mappers:
        mapper_class = getattr(mapper, "class_", None)
        mapper_table = getattr(mapper, "local_table", None)
        if mapper_class is None or mapper_table is None:
            continue
        declarations = relationship_declarations(mapper_class)
        if mapper_class is remap_cls:
            declarations = dict(remap_relationships)
        setattr(mapper_class, "__relationships__", declarations)
        mapped_specs.append((mapper_class, mapper_table, declarations))

    # This registry owns Stackemic's complete imperative mapper graph. Disposing
    # it cannot unmap unrelated SQLAlchemy declarative registries.
    registry_obj.dispose()

    for mapper_class, mapper_table, relationships in mapped_specs:
        table = remap_table if mapper_class is remap_cls else mapper_table
        _map_class(registry_obj, mapper_class, table, relationships)
        setattr(mapper_class, "__table__", table)


_CHECK_SQL_KEYWORDS = {
    "and",
    "as",
    "between",
    "case",
    "cast",
    "collate",
    "current_date",
    "current_time",
    "current_timestamp",
    "else",
    "end",
    "escape",
    "false",
    "glob",
    "in",
    "is",
    "like",
    "match",
    "not",
    "null",
    "or",
    "regexp",
    "then",
    "true",
    "when",
}


def _constraint_column_names(constraint: Constraint) -> tuple[str, ...]:
    if isinstance(constraint, ForeignKeyConstraint):
        return tuple(str(value) for value in constraint.column_keys)
    if isinstance(constraint, (PrimaryKeyConstraint, UniqueConstraint)):
        pending = getattr(constraint, "_pending_colargs", ())
        names: list[str] = []
        for value in pending:
            name = getattr(value, "name", value)
            if isinstance(name, str) and name:
                names.append(name)
        return tuple(names)
    if isinstance(constraint, CheckConstraint):
        columns = tuple(str(column.name) for column in constraint.columns)
        if columns:
            return columns
    return ()


def _validate_check_constraint_fields(constraint: CheckConstraint, field_names: set[str]) -> None:
    sqltext = str(constraint.sqltext)
    without_strings = re.sub(r"'(?:''|[^'])*'", " ", sqltext)
    for match in re.finditer(r"\b[A-Za-z_][A-Za-z0-9_]*\b", without_strings):
        token = match.group(0)
        lowered = token.lower()
        tail = without_strings[match.end() :].lstrip()
        if lowered in _CHECK_SQL_KEYWORDS or tail.startswith("("):
            continue
        if token not in field_names:
            raise ValueError(
                f"check constraint '{constraint.name}' references unknown field '{token}'."
            )


def _apply_constraints(
    table: Any,
    constraints: Optional[Sequence[Constraint]],
) -> None:
    if constraints is None:
        return
    if isinstance(constraints, (str, bytes)) or not isinstance(constraints, Sequence):
        raise TypeError("__constraints__ must be a list or tuple of SQLAlchemy constraints.")

    field_names = set(str(name) for name in table.c.keys())
    existing_names = {
        str(constraint.name)
        for constraint in table.constraints
        if getattr(constraint, "name", None)
    }
    declared_names: set[str] = set()
    allowed = (PrimaryKeyConstraint, UniqueConstraint, CheckConstraint, ForeignKeyConstraint)
    for constraint in constraints:
        if not isinstance(constraint, allowed):
            raise TypeError(
                "__constraints__ supports PrimaryKeyConstraint, UniqueConstraint, "
                "CheckConstraint, and ForeignKeyConstraint values."
            )
        name = str(getattr(constraint, "name", "") or "").strip()
        if not name:
            raise ValueError(
                f"{type(constraint).__name__} in __constraints__ must declare a non-empty name."
            )
        if name in declared_names:
            raise ValueError(f"duplicate constraint name '{name}'.")
        declared_names.add(name)

        for column_name in _constraint_column_names(constraint):
            if column_name not in field_names:
                raise ValueError(f"constraint '{name}' references unknown field '{column_name}'.")
        if isinstance(constraint, CheckConstraint):
            _validate_check_constraint_fields(constraint, field_names)

        if name in existing_names:
            continue
        try:
            attached_table = constraint.table
        except InvalidRequestError:
            attached_table = None
        if attached_table is not None and attached_table is not table:
            raise ValueError(
                f"constraint '{name}' is already attached to table '{attached_table.name}'."
            )
        table.append_constraint(constraint)
        existing_names.add(name)


def _name_implicit_constraints(table: Any, tablename: str) -> None:
    """Give every SQLite-supported table constraint a deterministic name."""

    for constraint in list(table.constraints):
        if getattr(constraint, "name", None):
            continue
        columns = tuple(str(column.name) for column in constraint.columns)
        suffix = "_".join(columns)
        if isinstance(constraint, PrimaryKeyConstraint):
            constraint.name = f"pk_{tablename}"
        elif isinstance(constraint, UniqueConstraint):
            name = f"uq_{tablename}_{suffix}"
            if bool(getattr(constraint, "_column_flag", False)):
                table.constraints.remove(constraint)
                for column in constraint.columns:
                    column.unique = False
                table.append_constraint(UniqueConstraint(*columns, name=name))
            else:
                constraint.name = name
        elif isinstance(constraint, ForeignKeyConstraint):
            constraint.name = f"fk_{tablename}_{suffix}"
        elif isinstance(constraint, CheckConstraint):
            digest = hashlib.sha256(str(constraint.sqltext).encode("utf-8")).hexdigest()[:10]
            constraint.name = f"ck_{tablename}_{digest}"


def _normalize_index(
    entry: Any,
    *,
    tablename: str,
) -> tuple[str, tuple[str, ...], bool]:
    if isinstance(entry, Mapping):
        unknown_keys = set(entry) - {"fields", "name", "unique"}
        if unknown_keys:
            raise ValueError(
                "Each __indexes__ mapping supports only fields, name, and unique; "
                f"unknown keys: {', '.join(sorted(str(key) for key in unknown_keys))}."
            )
        raw_fields = entry.get("fields")
        if isinstance(raw_fields, (str, bytes)) or not isinstance(raw_fields, (list, tuple)):
            raise TypeError("The fields value in each __indexes__ mapping must be a list or tuple.")
        raw_name = entry.get("name", "")
        if raw_name is not None and not isinstance(raw_name, str):
            raise TypeError("The name value in each __indexes__ mapping must be a string.")
        raw_unique = entry.get("unique", False)
        if not isinstance(raw_unique, bool):
            raise TypeError("The unique value in each __indexes__ mapping must be a boolean.")
        fields = tuple(str(value).strip() for value in raw_fields if str(value).strip())
        name = str(raw_name or "").strip()
        unique = raw_unique
    elif isinstance(entry, (list, tuple)):
        fields = tuple(str(value) for value in entry if str(value))
        name = ""
        unique = False
    else:
        raise TypeError(
            "Each __indexes__ entry must be a field list/tuple or a mapping with fields, name, and unique."
        )
    if not fields:
        raise ValueError("Each __indexes__ entry must declare at least one field.")
    if len(set(fields)) != len(fields):
        raise ValueError("Each __indexes__ entry must not repeat a field.")
    return name or f"ix_{tablename}_{'_'.join(fields)}", fields, unique


def _apply_indexes(table: Any, tablename: str, indexes: Optional[Iterable[Any]]) -> None:
    if not indexes:
        return
    existing_index_names = {index.name for index in table.indexes}
    declared_index_names: set[str] = set()
    for entry in indexes:
        idx_name, fields, unique = _normalize_index(entry, tablename=tablename)
        if idx_name in declared_index_names:
            raise ValueError(f"duplicate index name '{idx_name}'.")
        declared_index_names.add(idx_name)
        for field_name in fields:
            if field_name not in table.c:
                raise ValueError(f"index '{idx_name}' references unknown field '{field_name}'.")
        if idx_name in existing_index_names:
            continue
        Index(idx_name, *[table.c[field] for field in fields], unique=unique)
        existing_index_names.add(idx_name)


def map_model(
    cls: type,
    *,
    annotations: Dict[str, Any],
    relationships: Mapping[str, RelationshipDefinition],
    enums: Dict[str, Iterable[Any]],
    indexes: Optional[Iterable[Any]] = None,
    constraints: Optional[Sequence[Constraint]] = None,
    augment_existing: bool = False,
) -> None:
    registry_obj = _get_class_registry(cls, relationships)
    metadata = registry_obj.metadata
    # Only treat mappings/tables declared on this concrete class as existing.
    # Inherited __mapper__/__table__ from a parent model must not block mapping
    # of a subclass that declares a distinct __tablename__.
    has_mapper = "__mapper__" in getattr(cls, "__dict__", {})
    has_table = "__table__" in getattr(cls, "__dict__", {})

    if not augment_existing and (has_mapper or has_table):
        return

    mapper: Any = None
    mapped_columns: Dict[str, Column] = {}
    if has_mapper:
        try:
            mapper = orm_inspect(cls).mapper
            mapped_columns = dict(mapper.columns.items())
        except Exception as exc:
            raise RuntimeError(
                f"Cannot validate existing mapping for {cls.__name__}; "
                "existing mapper was not available."
            ) from exc

    tablename = getattr(cls, "__tablename__", None) or cls.__name__.lower()

    columns: list[Column] = []
    model_field_names: list[str] = []
    # Plain annotation defaults (``flag: bool = False``) apply on construction
    # and on insert. Inherited entries stay unless this class redeclares the field.
    field_defaults: dict[str, Any] = dict(getattr(cls, "__field_defaults__", {}))
    own_fields = local_annotations(cls)
    replaces_framework_id = _declares_own_key(cls, annotations, mapped_columns)
    for field_name, field_type in annotations.items():
        if field_name.startswith("_"):
            continue

        declared_here = field_name in own_fields
        if not declared_here and field_name in cls.__dict__ and cls.__dict__[field_name] is None:
            continue
        if field_name == "id" and replaces_framework_id:
            continue

        inherited = _InheritedField(None, None, _MISSING)
        if declared_here:
            field_attr = cls.__dict__.get(field_name)
        else:
            inherited = _inherited_field(cls, field_name)
            field_attr = inherited.declaration

        declared_column = mapped_columns.get(field_name, _declared_column(field_attr))
        if declared_column is None:
            declared_column = inherited.column
        has_value, value = plain_field_default(inherited.value, field_name=field_name)
        if declared_column is not None:
            column = declared_column if declared_here else _copy_column(declared_column, field_name)
            if field_name not in mapped_columns:
                _complete_mapped_column(field_attr, column, field_type, field_name, enums)
                if inherited.column is None:
                    field_defaults.pop(field_name, None)
                if has_value:
                    field_defaults[field_name] = value
                    ColumnDefault(value)._set_parent_with_dispatch(column)
            if not declared_here and isinstance(column.type, SAEnum) and field_name in enums:
                column.type = type_to_sqla(field_type, field_name, enums)
            if not getattr(column, "name", None):
                column.name = field_name
            if not getattr(column, "key", None):
                column.key = field_name
            if not has_mapper and field_attr is not column:
                setattr(cls, field_name, column)
            columns.append(column)
            model_field_names.append(field_name)
            continue

        base_type, nullable = unwrap_optional(field_type)
        col_type = type_to_sqla(base_type, field_name, enums)
        is_pk = field_name == "id"
        has_default, default = plain_field_default(field_attr, field_name=field_name)
        if has_value:
            has_default, default = True, value
        if has_default:
            field_defaults[field_name] = default
        else:
            field_defaults.pop(field_name, None)
            default = generated_id_default(field_name, base_type)

        column = Column(field_name, col_type, primary_key=is_pk, nullable=nullable, default=default)
        # Existing mappings own instrumented descriptors. Candidate columns must
        # not replace them before schema validation or an unchanged-schema return.
        if not has_mapper:
            setattr(cls, field_name, column)
        columns.append(column)
        model_field_names.append(field_name)

    setattr(
        cls,
        "__field_defaults__",
        {name: value for name, value in field_defaults.items() if name in model_field_names},
    )

    table = metadata.tables.get(tablename)
    if table is None and has_table:
        table = getattr(cls, "__table__")
    if table is None:
        table = Table(tablename, metadata, *columns)
    else:
        if not has_mapper:
            _warn_shared_table(cls, table)
        for column in columns:
            if column.name not in table.c:
                table.append_column(column)

    _apply_constraints(table, constraints)
    _name_implicit_constraints(table, tablename)
    _apply_indexes(table, tablename, indexes)

    if has_mapper and augment_existing:
        mapped_cols = set(mapped_columns)
        model_fields = set(model_field_names)
        table_cols = set(table.c.keys()) if table is not None else set()
        mapped_relationships = set(mapper.relationships.keys())
        relationship_names = set(relationships)
        unexpected_cols = mapped_cols - model_fields
        if unexpected_cols:
            raise RuntimeError(
                f"Cannot remap {cls.__name__}; mapped schema changed after first registration: "
                f"missing removal of mapped columns: {', '.join(sorted(unexpected_cols))}."
            )
        unexpected_relationships = mapped_relationships - relationship_names
        if unexpected_relationships:
            raise RuntimeError(
                f"Cannot remap {cls.__name__}; mapped relationships changed after first "
                "registration: missing removal of relationship declarations: "
                f"{', '.join(sorted(unexpected_relationships))}."
            )
        if model_fields == mapped_cols == table_cols and mapped_relationships == relationship_names:
            return

        if not model_fields.issubset(table_cols):
            raise RuntimeError(
                f"Cannot remap {cls.__name__} because table generation did not produce all "
                f"model fields. Missing: {', '.join(sorted(model_fields - table_cols))}."
            )

        # Remap all currently mapped classes from registry state so no post-map
        # property mutation APIs are needed.
        _remap_all_registry_mappers(
            registry_obj,
            cls,
            table,
            relationships,
        )
        return

    if has_table:
        raise RuntimeError(
            f"Cannot map {cls.__name__}; table exists but no active SQLAlchemy mapper."
        )

    _map_class(registry_obj, cls, table, relationships)
    setattr(cls, "__table__", cast(Any, table))
