"""Stack - composable model factory."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, ClassVar, Dict, Iterable, List, Optional, Tuple, Type, cast, get_type_hints

from ..context.endpoint import EndpointContext
from ..contracts.config import ConfigGraph
from ..factories.context import is_template_capture_active
from ..models.base import BaseModel, order_table_annotations
from ..models.enums import extract_enums
from ..models.namespaces import derive_namespace_alias, resolve_namespace_alias
from ..models.orm import (
    _copy_column,
    _declared_column,
    _declares_own_key,
    declared_field,
    map_model,
    relationship_declarations,
    resolve_model_annotations,
)
from .config_builder import build_stack_config
from .inputs import normalize_stack_inputs
from .interface_tree import StackInterfaceMixin
from .subclass_hooks import collect_stack_subclass_endpoints
from .surface_registry import get_stack_as_tables, get_surfaces, register

logger = logging.getLogger(__name__)

__all__ = [
    "Stack",
    "get_stack_as_tables",
    "get_surfaces",
    "register",
]


def _authored_stack_scope_id(cls: Type[Any]) -> str:
    seed = "|".join(
        (
            str(getattr(cls, "_stack_scope_id", "") or ""),
            str(getattr(cls, "__module__", "") or ""),
            str(getattr(cls, "__qualname__", getattr(cls, "__name__", "")) or ""),
        )
    )
    return f"stack_{hashlib.sha1(seed.encode('utf-8')).hexdigest()[:12]}"


def _is_single_base_stack_table(cls: Type[Any]) -> bool:
    primary_model = getattr(cls, "_primary_model", None)
    if not isinstance(primary_model, type) or not issubclass(primary_model, BaseModel):
        return False
    tablename = getattr(cls, "__tablename__", None)
    if not (isinstance(tablename, str) and bool(tablename.strip())):
        return False
    return "{" not in tablename and "}" not in tablename


def _inherit_app_base_fields(cls: Type[Any]) -> None:
    """Copy the fields of a reusable base that a ``Stack(AppBase)`` table does not declare.

    The generated Stack class does not derive from the base, so the table would lose them.
    A base with its own table keeps its fields there.
    """
    base = cls._primary_model
    if base is BaseModel or base._is_concrete_mapped_model():
        return
    own = dict(getattr(cls, "__annotations__", {}) or {})
    resolved = order_table_annotations(base, resolve_model_annotations(base, relationships={}))
    own_key = "id" in own or any(
        getattr(_declared_column(cls.__dict__.get(name)), "primary_key", False) for name in own
    )
    skip_id = own_key or _declares_own_key(base, resolved, {})
    fields: Dict[str, Any] = {}
    for name, annotation in resolved.items():
        depth, value = declared_field(base, name)
        if name.startswith("_") or base.__mro__[depth] is BaseModel:
            continue
        if name in own:
            fields[name] = own[name]
            continue
        if name in cls.__dict__ or (name == "id" and skip_id):
            continue
        fields[name] = annotation
        column = _declared_column(value)
        if column is not None:
            setattr(cls, name, _copy_column(column, name))
        elif value is not None:
            setattr(cls, name, value)
    cls.__annotations__ = {**fields, **own}
    if "__enums__" not in cls.__dict__ and base.__enums__:
        cls.__enums__ = base.__enums__


def _ensure_stack_table_identity(cls: Type[Any]) -> Dict[str, Any]:
    _inherit_app_base_fields(cls)
    annotations = dict(getattr(cls, "__annotations__", {}) or {})
    has_primary_key = "id" in annotations
    if not has_primary_key:
        for field_name in annotations:
            field = cls.__dict__.get(field_name)
            column = field if hasattr(field, "primary_key") else getattr(field, "column", None)
            if column is not None and bool(getattr(column, "primary_key", False)):
                has_primary_key = True
                break
    inherited_fields = (
        ("created_at", "updated_at") if has_primary_key else ("id", "created_at", "updated_at")
    )

    inherited_annotations: Dict[str, Any] = {}
    basemodel_annotations = get_type_hints(BaseModel)
    for field_name in inherited_fields:
        if field_name in annotations or field_name in cls.__dict__:
            continue
        inherited_annotations[field_name] = basemodel_annotations[field_name]
        source_column = BaseModel.__dict__[field_name]
        setattr(cls, field_name, source_column._copy())
    annotations.update(inherited_annotations)
    cls.__annotations__ = annotations
    return inherited_annotations


def _bootstrap_single_base_stack_table(cls: Type[Any]) -> None:
    inherited_annotations = _ensure_stack_table_identity(cls)
    relationships = relationship_declarations(cls)
    cls.__relationships__ = relationships
    try:
        annotations = resolve_model_annotations(
            cls,
            relationships=relationships,
        )
        annotations.update(inherited_annotations)
    except Exception as exc:
        raise RuntimeError(
            f"{cls.__name__} single-base Stack(BaseModel) annotations cannot be resolved ({exc})"
        ) from exc

    try:
        map_model(
            cls,
            annotations=annotations,
            relationships=relationships,
            enums=extract_enums(cls),
            indexes=cls.__dict__.get("__indexes__"),
            constraints=cls.__dict__.get("__constraints__"),
        )
    except Exception as exc:
        raise RuntimeError(
            f"SQLAlchemy mapping failed for single-base Stack(BaseModel) {cls.__name__}: {exc}"
        ) from exc


def Stack(
    primary: Type,
    *items: Any,
    parents: Iterable[Type] = (),
    constellations: Iterable[Type] = (),
    plugins: Iterable[Any] = (),
    disabled_plugins: Iterable[Any] = (),
    namespace_collision_policy: str = "error",
) -> Type:
    """Create a Stack class from model classes."""
    normalized = normalize_stack_inputs(
        primary,
        *items,
        parents=parents,
        constellations=constellations,
        plugins=plugins,
        disabled_plugins=disabled_plugins,
    )
    primary_model = normalized.primary
    regular_models = (primary_model, *tuple(normalized.models))
    constellation_models = tuple(normalized.constellations)

    for constellation in constellation_models:
        if hasattr(constellation, "resolve_templates"):
            constellation.resolve_templates(primary_model)

    shared_base_companions: Dict[str, Type] = {}
    for entry in normalized.ordered_items:
        if entry.kind not in ("model", "constellation"):
            continue
        target_model = entry.value
        if not isinstance(target_model, type):
            continue
        if primary_model is BaseModel:
            # Every model of the process inherits from BaseModel, so a namespace on it would reach
            # the models of other stacks and applications. Only the names are checked.
            companion_alias = resolve_namespace_alias(
                BaseModel,
                target_model,
                collision_policy=namespace_collision_policy,
                companions=shared_base_companions,
            )
            if companion_alias:
                shared_base_companions[companion_alias] = target_model
            continue
        if not hasattr(primary_model, "attach_namespace"):
            continue
        primary_model.attach_namespace(
            target_model,
            alias=derive_namespace_alias(target_model),
            namespace_collision_policy=namespace_collision_policy,
        )

    signature = tuple(
        sorted(
            f"{getattr(model, '__module__', 'unknown')}."
            f"{getattr(model, '__qualname__', getattr(model, '__name__', str(model)))}"
            for model in regular_models
        )
    )
    all_models = (*regular_models, *constellation_models)
    plugin_entries = tuple(normalized.plugins)
    disabled_plugin_entries = tuple(normalized.disabled_plugins)
    ordered_entries = tuple(normalized.ordered_items)
    stack_scope_id = normalized.scope_id

    logger.debug(
        "Creating Stack for %s", [getattr(model, "__name__", str(model)) for model in all_models]
    )

    class _StackBase(StackInterfaceMixin):
        """Generated Stack shell; config and interface work lives in dedicated modules."""

        _factory_models: Tuple[Type, ...] = all_models
        _regular_models: Tuple[Type, ...] = regular_models
        _constellations: Tuple[Type, ...] = constellation_models
        _signature: Tuple[str, ...] = signature
        __stackemic_signature__: Tuple[str, ...] = signature
        _surface_classes: List[Type] = []

        _config_cache: Optional[ConfigGraph] = None
        _primary_model: Optional[Type] = primary_model
        _stack_plugins = plugin_entries
        _stack_disabled_plugins = disabled_plugin_entries
        _stack_ordered_inputs = ordered_entries
        _stack_scope_id = stack_scope_id
        _stack_policy_defaults: Dict[str, Any] = {}
        _subclass_methods: Dict[str, Dict[str, Any]] = {}
        _subclass_private_methods: Dict[str, Dict[str, Any]] = {}
        _subclass_job_methods: Dict[str, Dict[str, Any]] = {}
        _subclass_network_methods: Dict[str, Dict[str, Any]] = {}
        _latest_subclass: Optional[Type] = None
        _config_cache_prefix: Optional[str] = None
        __applied_model_plugins__: ClassVar[Tuple[str, ...]]

        def __init__(self, *args: Any, context: Optional[EndpointContext] = None, **kwargs: Any):
            if args:
                raise TypeError(
                    f"{self.__class__.__name__} does not accept positional constructor arguments."
                )

            self._stack_context = context
            self._interface_methods = {}

            is_mapped_stack_table = _is_single_base_stack_table(self.__class__) and (
                hasattr(self.__class__, "__table__") or hasattr(self.__class__, "__mapper__")
            )
            if kwargs and is_mapped_stack_table:
                for key, value in kwargs.items():
                    setattr(self, key, value)
                return

            if kwargs:
                unexpected = next(iter(kwargs.keys()))
                raise TypeError(f"__init__() got an unexpected keyword argument '{unexpected}'")

            self._build_interface_tree()

        def __init_subclass__(cls, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls._stack_scope_id = _authored_stack_scope_id(cls)
            collect_stack_subclass_endpoints(
                cls,
                is_single_base_stack_table=_is_single_base_stack_table,
                bootstrap_single_base_stack_table=_bootstrap_single_base_stack_table,
                template_capture_active=is_template_capture_active,
            )

        @classmethod
        def get_primary_basemodel(cls) -> Optional[Type]:
            return cls._primary_model

        @classmethod
        def get_models(cls) -> Tuple[Type, ...]:
            return cls._regular_models

        @classmethod
        def get_plugins(cls) -> Tuple[Any, ...]:
            return cls._stack_plugins

        @classmethod
        def get_disabled_plugins(cls) -> Tuple[Any, ...]:
            return cls._stack_disabled_plugins

        @classmethod
        def apply_model_augmentations(cls, augmentations: Iterable[Any]) -> Tuple[str, ...]:
            """Apply model augmentations to a mapped authored Stack table."""
            if not isinstance(augmentations, (list, tuple)):
                raise TypeError(
                    f"{cls.__name__} model augmentations must be a list/tuple of "
                    "ModelAugmentation values."
                )

            applied: List[str] = []
            for augmentation in augmentations:
                if not hasattr(augmentation, "name") or not callable(
                    getattr(augmentation, "apply", None)
                ):
                    raise TypeError(
                        f"{cls.__name__} model augmentations must contain ModelAugmentation values."
                    )
                before_attrs = dict(cls.__dict__)
                augmentation.apply(cls)
                name = str(getattr(augmentation, "name", "") or "").strip() or "augmentation"
                cast(Any, BaseModel)._warn_plugin_overwrites.__func__(cls, name, before_attrs)
                applied.append(name)
            cls.__applied_model_plugins__ = tuple(applied)
            return cls.__applied_model_plugins__

        @classmethod
        def _extract_constraints(cls, field_obj: Any) -> Dict[str, Any]:
            return cast(
                Dict[str, Any],
                cast(Any, BaseModel)._extract_constraints.__func__(cls, field_obj),
            )

        @classmethod
        def _refresh_model_metadata(cls) -> None:
            """Refresh fields and ORM mapping after a model augmentation."""
            cast(Any, BaseModel)._extract_fields.__func__(cls)
            cast(Any, BaseModel)._extract_raw_fields.__func__(cls)
            cast(Any, BaseModel)._ensure_orm_mapping.__func__(cls, force=True)

        @classmethod
        def get_constellations(cls) -> Tuple[Type, ...]:
            return cls._constellations

        @classmethod
        def get_injected_models(cls) -> Dict[str, Type]:
            return {model.__name__: model for model in cls._factory_models}

        @classmethod
        def get_surfaces(cls) -> List[Type]:
            return list(cls._surface_classes)

        @classmethod
        def get_http_methods(cls) -> Dict[str, Dict[str, Any]]:
            return dict(getattr(cls, "_subclass_methods", {}) or {})

        @classmethod
        def get_private_methods(cls) -> Dict[str, Dict[str, Any]]:
            return dict(getattr(cls, "_subclass_private_methods", {}) or {})

        @classmethod
        def get_job_methods(cls) -> Dict[str, Dict[str, Any]]:
            return dict(getattr(cls, "_subclass_job_methods", {}) or {})

        @classmethod
        def get_network_methods(cls) -> Dict[str, Dict[str, Any]]:
            return dict(getattr(cls, "_subclass_network_methods", {}) or {})

        @classmethod
        def get_config(cls, prefix: str = "", *, name_prefix: str = "") -> ConfigGraph:
            return build_stack_config(cls, prefix=prefix, name_prefix=name_prefix)

        @classmethod
        def compute_hash(cls) -> str:
            return cls.get_config().hash

        @classmethod
        def invalidate_cache(cls) -> None:
            cls._config_cache = None
            cls._config_cache_prefix = None

    return _StackBase
