"""Namespace proxies for composed model access."""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass
from functools import wraps
from types import MappingProxyType
from typing import Any, Mapping, Optional, Type

from ..context.endpoint import EndpointContext, get_current_endpoint_context

_COLLISION_POLICIES = {"error", "fallback", "skip"}

_RESERVED_ALIASES = {
    "app",
    "request",
    "route_spec",
    "session",
    "current_user",
    "transaction",
    "jobs",
    "job",
    "events",
    "audit",
}

_ALIAS_SUFFIXES = ("Model", "Constellation")


def _camel_to_snake(value: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", value).lower()


def _normalize_alias(alias: str) -> str:
    cleaned = _camel_to_snake(alias.strip()).strip("_")
    return cleaned


def derive_namespace_alias(model_class: Type[Any]) -> str:
    explicit = getattr(model_class, "__namespace__", None)
    if isinstance(explicit, str) and explicit.strip():
        alias = _normalize_alias(explicit)
        if alias:
            return alias

    class_name = getattr(model_class, "__name__", "model")
    for suffix in _ALIAS_SUFFIXES:
        if class_name.endswith(suffix) and len(class_name) > len(suffix):
            class_name = class_name[: -len(suffix)]
            break

    alias = _normalize_alias(class_name)
    return alias or "model"


def _is_endpoint_callable(candidate: Any) -> bool:
    return callable(candidate) and getattr(candidate, "_http_metadata", None) is not None


@dataclass(frozen=True)
class ModelNamespaceProxy:
    owner_model: Type[Any]
    target_model: Type[Any]
    alias: str

    def __getattr__(self, attr_name: str) -> Any:
        target_attr = getattr(self.target_model, attr_name)
        if not callable(target_attr):
            return target_attr

        @wraps(target_attr)
        def _invoke(*args: Any, **kwargs: Any) -> Any:
            if _is_endpoint_callable(target_attr):
                if args and isinstance(args[0], EndpointContext):
                    return target_attr(*args, **kwargs)

                context = get_current_endpoint_context()
                if context is None:
                    raise RuntimeError(
                        f"{self.owner_model.__name__}.{self.alias}.{attr_name} "
                        "requires an active endpoint context."
                    )
                return target_attr(context, *args, **kwargs)

            return target_attr(*args, **kwargs)

        return _invoke


@dataclass(frozen=True)
class ModelNamespaceDescriptor:
    owner_model: Type[Any]
    target_model: Type[Any]
    alias: str

    def __get__(self, instance: Any, owner: Optional[Type[Any]] = None) -> ModelNamespaceProxy:
        return ModelNamespaceProxy(
            owner_model=self.owner_model,
            target_model=self.target_model,
            alias=self.alias,
        )


def _next_available_alias(
    owner_model: Type[Any], alias: str, companions: Mapping[str, Type[Any]]
) -> str:
    candidate = alias
    index = 2
    while candidate in owner_model.__dict__ or candidate in companions:
        candidate = f"{alias}_{index}"
        index += 1
    return candidate


def _normalize_collision_policy(raw: Optional[str]) -> str:
    policy = str(raw or "error").strip().lower()
    if policy not in _COLLISION_POLICIES:
        return "error"
    return policy


def resolve_namespace_alias(
    owner_model: Type[Any],
    target_model: Type[Any],
    *,
    alias: Optional[str] = None,
    collision_policy: str = "error",
    companions: Mapping[str, Type[Any]] = MappingProxyType({}),
) -> str:
    """Return the alias of ``target_model`` on ``owner_model`` without writing it.

    ``companions`` are the aliases that the caller gave and did not write on ``owner_model``.
    The alias is empty when the policy drops it.
    """
    policy = _normalize_collision_policy(collision_policy)
    resolved_alias = _normalize_alias(alias or derive_namespace_alias(target_model))
    if not resolved_alias:
        resolved_alias = "model"

    if resolved_alias in _RESERVED_ALIASES:
        fallback = f"{resolved_alias}_model"
        if policy == "error":
            raise RuntimeError(
                f"{owner_model.__name__}: namespace alias '{resolved_alias}' is reserved. "
                "Pass collision_policy='fallback' to auto-renaming or collision_policy='skip' "
                "to drop attach."
            )
        if policy == "skip":
            return ""
        warnings.warn(
            f"{owner_model.__name__}: namespace alias '{resolved_alias}' is reserved; "
            f"using '{fallback}' instead.",
            UserWarning,
            stacklevel=3,
        )
        resolved_alias = fallback

    existing = owner_model.__dict__.get(resolved_alias)
    attached = companions.get(resolved_alias)
    if isinstance(existing, ModelNamespaceDescriptor):
        attached = existing.target_model
    if (existing is not None or attached is not None) and attached is not target_model:
        if policy == "error":
            raise RuntimeError(
                f"{owner_model.__name__}: namespace alias '{resolved_alias}' already exists "
                "and no namespace_collision_policy override was provided."
            )
        if policy == "skip":
            return ""

        fallback_alias = _next_available_alias(owner_model, f"{resolved_alias}_ns", companions)
        warnings.warn(
            f"{owner_model.__name__}: namespace alias '{resolved_alias}' already exists; "
            f"using '{fallback_alias}' instead.",
            UserWarning,
            stacklevel=3,
        )
        resolved_alias = fallback_alias

    return resolved_alias


def register_model_namespace(
    owner_model: Type[Any],
    target_model: Type[Any],
    *,
    alias: Optional[str] = None,
    collision_policy: str = "error",
) -> str:
    resolved_alias = resolve_namespace_alias(
        owner_model,
        target_model,
        alias=alias,
        collision_policy=collision_policy,
    )
    if not resolved_alias:
        return ""

    descriptor = ModelNamespaceDescriptor(
        owner_model=owner_model,
        target_model=target_model,
        alias=resolved_alias,
    )
    setattr(owner_model, resolved_alias, descriptor)

    namespaces = getattr(owner_model, "__model_namespaces__", None)
    if not isinstance(namespaces, dict):
        namespaces = {}
        setattr(owner_model, "__model_namespaces__", namespaces)
    namespaces[resolved_alias] = target_model

    return resolved_alias


__all__ = [
    "ModelNamespaceProxy",
    "ModelNamespaceDescriptor",
    "derive_namespace_alias",
    "register_model_namespace",
    "resolve_namespace_alias",
]
