"""
BaseModel - Core SQLAlchemy-backed model class for Stackemic.

Provides SQLAlchemy mapping, metadata extraction, and HTTP endpoint registration.
"""

from __future__ import annotations

import inspect
import logging
import uuid
import warnings
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Mapping, Optional, Type, cast

from sqlalchemy import Column, DateTime, String

from stackemic.transport.routes import path_parameter_names

from ..contracts.config import ModelSpec
from ..contracts.docs import merge_endpoint_doc
from ..contracts.field_docs import (
    annotation_field_descriptions,
    column_description,
    declared_field_column,
)
from ..contracts.typing import endpoint_type_info
from ..schema.field_metadata import extract_field_metadata
from .column_types import UUIDType
from .decorators import EndpointMethod, endpoint_is_async, endpoint_original
from .enums import extract_enums
from .method_kinds import ROOT_VERBS, declared_kind, is_private_function
from .orm import (
    declared_field,
    generated_id_default,
    local_annotations,
    map_model,
    relationship_declarations,
    resolve_model_annotations,
    unwrap_optional,
)

logger = logging.getLogger(__name__)


def order_table_annotations(cls: type, annotations: Mapping[str, Any]) -> Dict[str, Any]:
    """Order table fields as declared, with fields inherited from BaseModel last.

    A single-base Stack(BaseModel) table renders the same order, because it
    appends the BaseModel fields it copies after its own declarations.
    """
    ordered: Dict[str, Any] = {}
    for owner in reversed(cls.__mro__):
        if owner is BaseModel:
            continue
        for field_name in local_annotations(owner):
            if field_name in annotations and field_name not in ordered:
                ordered[field_name] = annotations[field_name]
    for field_name, annotation in annotations.items():
        ordered.setdefault(field_name, annotation)
    return ordered


def _default_id() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _declared_column(field_obj: Any) -> Column | None:
    if isinstance(field_obj, Column):
        return field_obj
    column = getattr(field_obj, "column", None)
    if isinstance(column, Column):
        return column
    return None


def _type_info_payload(type_info: Any) -> Dict[str, Any]:
    parameters = dict(type_info.parameters)
    return {
        "parameters": parameters,
        "return_type": type_info.return_type,
        "return_type_str": (
            str(type_info.return_type) if type_info.return_type is not None else "None"
        ),
        "type_specs": {
            name: str(annotation) if annotation is not None else "Any"
            for name, annotation in parameters.items()
        },
        "parameter_descriptions": dict(type_info.parameter_descriptions),
    }


class BaseModel:
    """
    Base class for Stackemic models.

    Provides:
    - Field extraction from type annotations
    - HTTP method registration via decorators
    - Unified configuration via get_config()

    Usage:
        class User(BaseModel):
            __tablename__ = "users"
            name: str
            email: str

            @GET
            def list(self):
                return Session.query(User).all()

            @POST
            def create(self, name, email):
                user = User(name=name, email=email)
                Session.add(user)
                return user
    """

    # Class attributes (set by subclasses)
    if TYPE_CHECKING:
        # A model may declare an id of any type, and a type checker accepts that only for Any.
        id: Any
    else:
        id: str = Column(String(36), primary_key=True, default=_default_id)
    created_at: datetime = cast(Any, Column(DateTime, default=_utc_now, nullable=False))
    updated_at: datetime = cast(
        Any,
        Column(DateTime, default=_utc_now, onupdate=_utc_now, nullable=False),
    )
    __tablename__: Optional[str] = None
    __route__: Optional[str] = None
    __enums__: Optional[Dict[str, List[Any]]] = None
    # Model plugins are applied through the unified `plugins=[...]` surface.
    __applied_model_plugins__: tuple[str, ...]
    # Metadata containers (populated during __init_subclass__)
    __fields__: Dict[str, Dict[str, Any]]
    __raw_fields__: Dict[str, Dict[str, Any]]
    __relationships__: Dict[str, Any]
    __http_methods__: Dict[str, Dict[str, Any]]
    __private_methods__: Dict[str, Dict[str, Any]]
    __job_methods__: Dict[str, Dict[str, Any]]
    __network_methods__: Dict[str, Dict[str, Any]]
    __method_references__: Dict[str, Dict[str, Any]]
    __model_namespaces__: Dict[str, Type[Any]]

    @classmethod
    def _init_metadata(cls) -> None:
        """Initialize metadata containers."""
        cls.__fields__ = {}
        cls.__raw_fields__ = {}
        cls.__relationships__ = {}
        cls.__http_methods__ = {}
        cls.__private_methods__ = {}
        cls.__job_methods__ = {}
        cls.__network_methods__ = {}
        cls.__method_references__ = {}
        cls.__applied_model_plugins__ = ()
        cls.__model_namespaces__ = {}

    @classmethod
    def __init_subclass__(
        cls,
        **kwargs: Any,
    ) -> None:
        """Process model when subclassed."""
        if "model_plugins" in kwargs:
            raise TypeError(
                f"{cls.__name__} uses removed model declaration via `model_plugins`.\n"
                "Pass model augmentation plugins through plugins=[...] or Stack(..., Plugin)."
            )
        if "__model_plugins__" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} uses removed `__model_plugins__`. "
                "Pass model augmentation plugins through plugins=[...] or Stack(..., Plugin)."
            )
        super().__init_subclass__(**kwargs)
        if not cls._prepare_subclass_bootstrap(kwargs):
            return

        logger.debug(f"Processing model: {cls.__name__}")

        cls._bootstrap_model_class()
        logger.debug(f"Model {cls.__name__} processed")

    @classmethod
    def _prepare_subclass_bootstrap(cls, kwargs: Dict[str, Any]) -> bool:
        """Validate bootstrap inputs and guard duplicate processing."""
        if "model_plugins" in kwargs:
            raise TypeError(
                f"{cls.__name__} uses removed model declaration via `model_plugins`.\n"
                "Pass model augmentation plugins through plugins=[...] or Stack(..., Plugin)."
            )
        if "__model_plugins__" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} uses removed `__model_plugins__`. "
                "Pass model augmentation plugins through plugins=[...] or Stack(..., Plugin)."
            )

        if bool(cls.__dict__.get("__stackemic_bootstrapped__", False)):
            return False
        setattr(cls, "__stackemic_bootstrapped__", True)
        return True

    @classmethod
    def _bootstrap_model_class(cls) -> None:
        cls._init_metadata()
        cls._extract_fields()
        cls._extract_raw_fields()
        if cls._is_concrete_mapped_model():
            cls._validate_concrete_model_contract()
            cls._ensure_orm_mapping()
        cls._process_methods()

    @classmethod
    def _is_concrete_mapped_model(cls) -> bool:
        tablename = getattr(cls, "__tablename__", None)
        if not isinstance(tablename, str) or not tablename.strip():
            return False
        return "{" not in tablename and "}" not in tablename

    @classmethod
    def _validate_concrete_model_contract(cls) -> None:
        if not isinstance(getattr(cls, "__tablename__", None), str) or not cls.__tablename__:
            raise RuntimeError(
                f"Concrete BaseModel {cls.__name__} must declare __tablename__ explicitly."
            )

        own_fields = local_annotations(cls)
        has_explicit_id_override = "id" in own_fields
        has_explicit_primary_key = any(
            (column := _declared_column(cls.__dict__.get(field_name))) is not None
            and getattr(column, "primary_key", False)
            for field_name in own_fields
        )

        if (
            "id" not in getattr(cls, "__fields__", {})
            and not has_explicit_id_override
            and not has_explicit_primary_key
        ):
            raise RuntimeError(
                f"Concrete BaseModel {cls.__name__} must expose id through BaseModel or an explicit override."
            )

    @classmethod
    def apply_model_augmentations(
        cls,
        augmentations: Iterable[Any],
    ) -> tuple[str, ...]:
        """Apply explicit model augmentations to this model."""
        if not isinstance(augmentations, (list, tuple)):
            raise TypeError(
                f"{cls.__name__} model augmentations must be a list/tuple of ModelAugmentation values."
            )

        raw_augmentations = list(augmentations)
        if not raw_augmentations:
            cls.__applied_model_plugins__ = ()
            return tuple()

        applied: list[str] = []
        for augmentation in raw_augmentations:
            if not hasattr(augmentation, "name") or not callable(
                getattr(augmentation, "apply", None)
            ):
                raise TypeError(
                    f"{cls.__name__} model augmentations must contain ModelAugmentation values."
                )

            before_attrs = dict(cls.__dict__)
            augmentation.apply(cls)
            augmentation_name = str(augmentation.name or "").strip() or "augmentation"
            cls._warn_plugin_overwrites(augmentation_name, before_attrs)
            applied.append(augmentation_name)

        cls.__applied_model_plugins__ = tuple(applied)
        return cls.__applied_model_plugins__

    @classmethod
    def _warn_plugin_overwrites(
        cls,
        plugin_name: str,
        before_attrs: Dict[str, Any],
    ) -> None:
        ignored = {
            "__dict__",
            "__weakref__",
            "__module__",
            "__doc__",
            "__annotations__",
        }
        after_attrs = cls.__dict__

        for attr_name, previous_value in before_attrs.items():
            if attr_name in ignored or attr_name.startswith("__"):
                continue
            if attr_name not in after_attrs:
                continue

            current_value = after_attrs[attr_name]
            if current_value is previous_value:
                continue

            warnings.warn(
                f"{cls.__name__}: plugin '{plugin_name}' overwrote existing attribute "
                f"'{attr_name}'.",
                UserWarning,
                stacklevel=3,
            )

    @classmethod
    def attach_namespace(
        cls,
        target_model: Type[Any],
        *,
        alias: Optional[str] = None,
        namespace_collision_policy: str = "error",
    ) -> str:
        from .namespaces import register_model_namespace

        return register_model_namespace(
            cls,
            target_model,
            alias=alias,
            collision_policy=namespace_collision_policy,
        )

    @classmethod
    def get_model_namespaces(cls) -> Dict[str, Type[Any]]:
        namespaces = getattr(cls, "__model_namespaces__", {})
        if not isinstance(namespaces, dict):
            return {}
        return dict(namespaces)

    @classmethod
    def get_method_references(cls) -> Dict[str, Dict[str, Any]]:
        """Return a copy of registered method references."""
        references = getattr(cls, "__method_references__", {})
        if not isinstance(references, dict):
            return {}
        return {str(name): dict(spec) for name, spec in dict(references).items()}

    @classmethod
    def _extract_fields(cls) -> None:
        """Extract field definitions from type annotations."""
        relationships = relationship_declarations(cls)
        cls.__relationships__ = relationships
        try:
            annotations = resolve_model_annotations(
                cls,
                relationships=relationships,
            )
        except Exception as exc:
            raise RuntimeError(
                f"{cls.__name__} field extraction failed: type annotations "
                f"cannot be resolved ({exc})"
            ) from exc

        cls.__fields__ = {}
        annotation_descriptions = annotation_field_descriptions(cls)
        for field_name, field_type in annotations.items():
            if field_name.startswith("_"):
                continue
            # Allow explicit per-class identity removal (for strict fail-fast contract tests).
            if (
                field_name not in cls.__dict__.get("__annotations__", {})
                and field_name in cls.__dict__
                and cls.__dict__[field_name] is None
            ):
                continue

            _, original_field = declared_field(cls, field_name)
            if original_field is None:
                generator = generated_id_default(field_name, unwrap_optional(field_type)[0])
                if generator is not None:
                    original_field = Column(UUIDType(), primary_key=True, default=generator)

            # Extract constraints
            constraints = cls._extract_constraints(original_field)
            description = column_description(declared_field_column(original_field))
            if description is None:
                description = annotation_descriptions.get(field_name)
            metadata = extract_field_metadata(
                field_name=field_name,
                field_type=field_type,
                field_obj=original_field,
                constraints=constraints,
                description=description,
            )
            cls.__fields__[field_name] = {
                "name": metadata.name,
                "python_type": metadata.python_type,
                "nullable": metadata.nullable,
                "has_default": metadata.has_default,
                "default": metadata.default,
                "constraints": metadata.constraints,
                "description": metadata.description,
            }

    @classmethod
    def _extract_constraints(cls, field_obj: Any) -> Dict[str, Any]:
        """Extract constraints from a Field object."""
        constraints: Dict[str, Any] = {}

        if field_obj is None:
            return constraints

        if hasattr(field_obj, "metadata") and field_obj.metadata:
            for constraint in field_obj.metadata:
                if hasattr(constraint, "__class__"):
                    name = constraint.__class__.__name__
                    if name == "MinLen":
                        constraints["min_length"] = getattr(constraint, "min_length", None)
                    elif name == "MaxLen":
                        constraints["max_length"] = getattr(constraint, "max_length", None)
                    elif name == "Ge":
                        constraints["ge"] = getattr(constraint, "ge", None)
                    elif name == "Le":
                        constraints["le"] = getattr(constraint, "le", None)
                    elif name == "Gt":
                        constraints["gt"] = getattr(constraint, "gt", None)
                    elif name == "Lt":
                        constraints["lt"] = getattr(constraint, "lt", None)

        return constraints

    @classmethod
    def _extract_raw_fields(cls) -> None:
        """Extract raw field objects for ORM mapping."""
        relationships = relationship_declarations(cls)
        cls.__relationships__ = relationships
        try:
            annotations = resolve_model_annotations(
                cls,
                relationships=relationships,
            )
        except Exception as exc:
            raise RuntimeError(
                f"{cls.__name__} raw field extraction failed: type annotations "
                f"cannot be resolved ({exc})"
            ) from exc

        cls.__raw_fields__ = {}
        for field_name, field_type in annotations.items():
            if field_name.startswith("_"):
                continue
            if (
                field_name not in cls.__dict__.get("__annotations__", {})
                and field_name in cls.__dict__
                and cls.__dict__[field_name] is None
            ):
                continue

            _, field_attr = declared_field(cls, field_name)
            cls.__raw_fields__[field_name] = {
                "name": field_name,
                "type_annotation": field_type,
                "field_object": field_attr,
                "primary_key": False,
            }

    @classmethod
    def _ensure_orm_mapping(cls, *, force: bool = False) -> None:
        """Map the model class to a SQLAlchemy table."""
        relationships = relationship_declarations(cls)
        cls.__relationships__ = relationships
        try:
            annotations = resolve_model_annotations(
                cls,
                relationships=relationships,
            )
        except Exception as exc:
            raise RuntimeError(
                f"{cls.__name__} SQLAlchemy mapping failed: annotations cannot be resolved ({exc})"
            ) from exc

        try:
            enums = extract_enums(cls)
            indexes = cls.__dict__.get("__indexes__")
            constraints = cls.__dict__.get("__constraints__")
            map_model(
                cls,
                annotations=order_table_annotations(cls, annotations),
                relationships=relationships,
                enums=enums,
                indexes=indexes,
                constraints=constraints,
                augment_existing=force,
            )
        except Exception as exc:
            raise RuntimeError(f"SQLAlchemy mapping failed for {cls.__name__}: {exc}") from exc

    @classmethod
    def _process_methods(cls) -> None:
        """Classify the methods of the class by kind and register them."""
        for name in dir(cls):
            if name.startswith("_"):
                continue

            defining, raw = None, None
            for base in cls.__mro__:
                if name in getattr(base, "__dict__", {}):
                    defining, raw = base, base.__dict__[name]
                    break

            try:
                attr = getattr(cls, name)
            except Exception:
                continue

            if not callable(attr):
                continue

            metadata = getattr(attr, "_http_metadata", None)
            if getattr(endpoint_original(attr), "_stackemic_stream", False) and not metadata:
                raise TypeError("@STREAM requires an HTTP endpoint decorator.")

            declared = declared_kind(cls.__name__, name, attr)
            if declared is not None:
                kind, kind_metadata = declared
                if kind == "job":
                    cls._register_job_method(name, attr, dict(kind_metadata))
                elif kind == "network":
                    cls._register_network_method(name, attr, dict(kind_metadata))
                elif kind == "watch":
                    cls._register_private_method(
                        name, attr, {"watchers": dict(kind_metadata["watchers"])}
                    )
                else:
                    if isinstance(raw, (staticmethod, classmethod)):
                        raise TypeError(
                            f"{cls.__name__}.{name} uses unsupported descriptor style for "
                            "endpoint methods."
                        )
                    cls._register_endpoint(name, attr, dict(kind_metadata))
                continue

            if name in ROOT_VERBS:
                # Root-verb convention.
                cls._register_root_verb(name, attr)
                continue

            if (
                defining is not None
                and defining is not BaseModel
                and issubclass(defining, BaseModel)
                and is_private_function(raw)
            ):
                cls._register_private_method(name, attr, None)

    @classmethod
    def _register_private_method(
        cls,
        name: str,
        method: Callable,
        metadata: Optional[Dict[str, Any]],
    ) -> None:
        """Register a private method: an endpoint method that no route exposes."""
        method = endpoint_original(method)
        descriptor = None
        for base in cls.__mro__:
            if name in getattr(base, "__dict__", {}):
                descriptor = base.__dict__[name]
                break
        if isinstance(descriptor, (staticmethod, classmethod)):
            raise TypeError(
                f"{cls.__name__}.{name} uses unsupported descriptor style for private methods."
            )
        cls._validate_endpoint_signature(name, method)
        type_info = _type_info_payload(endpoint_type_info(cls, method))
        if inspect.isfunction(cls.__dict__.get(name)):
            setattr(cls, name, EndpointMethod(method))
        cls.__private_methods__[name] = {
            "method_name": name,
            "type_info": type_info,
            "original_method": method,
            "metadata": dict(metadata or {}),
        }

    @classmethod
    def _register_job_method(
        cls,
        name: str,
        method: Callable,
        metadata: Dict[str, Any],
    ) -> None:
        """Register an async durable job operation."""
        method = endpoint_original(method)
        descriptor = None
        for base in cls.__mro__:
            if name in getattr(base, "__dict__", {}):
                descriptor = base.__dict__[name]
                break
        if isinstance(descriptor, (staticmethod, classmethod)):
            raise TypeError(
                f"{cls.__name__}.{name} uses unsupported descriptor style for job methods."
            )
        if inspect.isasyncgenfunction(method) or not inspect.iscoroutinefunction(method):
            raise TypeError(f"{cls.__name__}.{name} must be an async coroutine job handler.")
        cls._validate_endpoint_signature(name, method)
        cls.__job_methods__[name] = {
            "method_name": name,
            "type_info": _type_info_payload(endpoint_type_info(cls, method)),
            "original_method": method,
            "metadata": metadata,
        }

    @classmethod
    def _register_network_method(
        cls,
        name: str,
        method: Callable,
        metadata: Dict[str, Any],
    ) -> None:
        """Register an async lease-backed network task operation."""
        method = endpoint_original(method)
        descriptor = None
        for base in cls.__mro__:
            if name in getattr(base, "__dict__", {}):
                descriptor = base.__dict__[name]
                break
        if isinstance(descriptor, (staticmethod, classmethod)):
            raise TypeError(
                f"{cls.__name__}.{name} uses unsupported descriptor style for network methods."
            )
        if inspect.isasyncgenfunction(method) or not inspect.iscoroutinefunction(method):
            raise TypeError(
                f"{cls.__name__}.{name} must be an async coroutine network task handler."
            )
        cls._validate_endpoint_signature(name, method)
        cls.__network_methods__[name] = {
            "method_name": name,
            "type_info": _type_info_payload(endpoint_type_info(cls, method)),
            "original_method": method,
            "metadata": metadata,
        }

    @classmethod
    def _register_endpoint(cls, name: str, method: Callable, metadata: Dict[str, Any]) -> None:
        """Register an endpoint from decorator metadata."""
        method = endpoint_original(method)
        http_method = metadata.get("method", "GET")
        # Get route from metadata - preserve None for "not set" semantics
        # - None: Stack will use method name fallback
        # - "": explicitly empty, Stack uses root path
        # - "something": Stack uses this route segment
        route = metadata.get("route")

        cls._validate_endpoint_signature(name, method)

        # Extract type info (`self` excluded from HTTP parameters)
        type_info = _type_info_payload(endpoint_type_info(cls, method))

        path_params = list(path_parameter_names(route))

        cls.__http_methods__[name] = {
            "http_method": http_method,
            "route": route,
            "method_name": name,
            "is_async": endpoint_is_async(method),
            "stream": metadata.get("stream", False),
            "autostart": tuple(metadata.get("autostart", ()) or ()),
            "autostart_scope": str(metadata.get("autostart_scope", "application")),
            "cache_ttl": metadata.get("cache_ttl"),
            "max_body_bytes": metadata.get("max_body_bytes"),
            "websocket_message_schema": metadata.get("websocket_message_schema"),
            "response_status": metadata.get("response_status"),
            "policies": metadata.get("policies", {}),
            "type_info": type_info,
            "original_method": method,
            "metadata": metadata,
            "path_params": path_params,
            "doc": merge_endpoint_doc(metadata.get("doc"), method),
        }

        cls.__method_references__[name] = {
            "method": method,
            "class_ref": cls,
            "metadata": metadata,
            "type_info": type_info,
        }

    @classmethod
    def _register_root_verb(cls, name: str, method: Callable) -> None:
        """Register a root-verb method (get, post, etc.)."""
        method = endpoint_original(method)
        verb_map = {
            "get": "GET",
            "post": "POST",
            "put": "PUT",
            "patch": "PATCH",
            "delete": "DELETE",
        }
        http_method = verb_map.get(name.lower(), "GET")

        cls._validate_endpoint_signature(name, method)

        type_info = _type_info_payload(endpoint_type_info(cls, method))

        metadata = {
            "method": http_method,
            "route": "",
            "is_async": endpoint_is_async(method),
            "stream": False,
            "autostart": (),
            "autostart_scope": "application",
            "cache_ttl": None,
            "max_body_bytes": None,
            "policies": {
                "validation": {"enabled": True},
            },
        }

        if not isinstance(cls.__dict__.get(name), EndpointMethod):
            setattr(cls, name, EndpointMethod(method))

        cls.__http_methods__[name] = {
            "http_method": http_method,
            "route": "",
            "method_name": name,
            "is_async": endpoint_is_async(method),
            "stream": False,
            "autostart": (),
            "autostart_scope": "application",
            "cache_ttl": None,
            "max_body_bytes": None,
            "policies": {
                "validation": {"enabled": True},
            },
            "type_info": type_info,
            "original_method": method,
            "metadata": metadata,
            "path_params": [],
            "doc": merge_endpoint_doc(None, method),
        }

        cls.__method_references__[name] = {
            "method": method,
            "class_ref": cls,
            "metadata": metadata,
            "type_info": type_info,
        }

    @classmethod
    def _validate_endpoint_signature(cls, name: str, method: Callable) -> None:
        """Enforce context-style endpoint signatures: first argument must be `self`."""
        try:
            sig = inspect.signature(method)
        except Exception as exc:
            raise TypeError(
                f"{cls.__name__}.{name} has an unsupported endpoint signature."
            ) from exc

        params = list(sig.parameters.values())
        if not params or params[0].name != "self":
            raise TypeError(
                f"{cls.__name__}.{name} must declare `self` as its first parameter. "
                "Endpoint handlers are context-style."
            )

        if params[0].kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            raise TypeError(
                f"{cls.__name__}.{name} has invalid first parameter. "
                "Use `self` as a normal positional parameter."
            )

        for param in params[1:]:
            if param.name == "cls":
                raise TypeError(
                    f"{cls.__name__}.{name} must not declare `cls`; use only `self` context."
                )

    @classmethod
    def get_route_base(cls) -> str:
        """Get the base route path for this model."""
        # Prefer explicit __route__
        route = getattr(cls, "__route__", None)
        if isinstance(route, str) and route.strip():
            return route.strip().lstrip("/")

        # Fall back to __tablename__
        tablename = getattr(cls, "__tablename__", None)
        if isinstance(tablename, str) and tablename.strip():
            return tablename.strip()

        # Default to lowercase class name
        return cls.__name__.lower()

    @classmethod
    def get_config(cls) -> Dict[str, Any]:
        """
        Get complete model configuration.

        Returns a dict with all metadata needed by Stack and adapters.
        """
        return {
            "model_class": cls,
            "model_name": cls.__name__,
            "table_name": getattr(cls, "__tablename__", cls.__name__.lower()),
            "route_base": cls.get_route_base(),
            "fields": getattr(cls, "__fields__", {}),
            "raw_fields": getattr(cls, "__raw_fields__", {}),
            "enums": extract_enums(cls),
            "http_methods": getattr(cls, "__http_methods__", {}),
            "method_references": getattr(cls, "__method_references__", {}),
        }

    @classmethod
    def get_http_methods(cls) -> Dict[str, Dict[str, Any]]:
        """Get all registered HTTP methods."""
        return dict(getattr(cls, "__http_methods__", {}))

    @classmethod
    def get_private_methods(cls) -> Dict[str, Dict[str, Any]]:
        """Get private methods without projecting them as routes."""
        return dict(getattr(cls, "__private_methods__", {}))

    @classmethod
    def get_job_methods(cls) -> Dict[str, Dict[str, Any]]:
        """Get durable job methods without projecting them as routes."""
        return dict(getattr(cls, "__job_methods__", {}))

    @classmethod
    def get_network_methods(cls) -> Dict[str, Dict[str, Any]]:
        """Get lease-backed network methods without projecting them as routes."""
        return dict(getattr(cls, "__network_methods__", {}))

    @classmethod
    def get_model_spec(cls) -> ModelSpec:
        """Get a ModelSpec representation of this model."""
        from ..contracts.config import FieldSpec as ConfigFieldSpec

        fields = []
        for name, info in cls.__fields__.items():
            fields.append(
                ConfigFieldSpec(
                    name=name,
                    type=str(info.get("python_type", "Any")),
                    required=not info.get("nullable", False) and not info.get("has_default", False),
                    default=info.get("default"),
                    constraints=info.get("constraints", {}),
                )
            )

        route_base = getattr(cls, "__route__", None)
        if not isinstance(route_base, str) or not route_base:
            route_base = getattr(cls, "__tablename__", cls.__name__.lower())
        return ModelSpec(
            name=cls.__name__,
            qualified_name=f"{cls.__module__}.{cls.__qualname__}",
            tablename=getattr(cls, "__tablename__", cls.__name__.lower()),
            route_base=str(route_base),
            fields=fields,
            enums=extract_enums(cls),
        )
