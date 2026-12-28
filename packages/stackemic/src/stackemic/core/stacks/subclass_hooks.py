"""Endpoint-method detection, signature validation, and config-cache invalidation for Stack subclasses."""

from __future__ import annotations

import inspect
import logging
from typing import Any, Callable, Type, cast

from stackemic.transport.routes import path_parameter_names

from ..contracts.docs import merge_endpoint_doc
from ..contracts.typing import endpoint_type_info
from ..models.decorators import (
    EndpointMethod,
    JobMethod,
    NetworkMethod,
    endpoint_is_async,
    endpoint_original,
)
from ..models.method_kinds import ROOT_VERBS, declared_kind, is_private_function
from .surface_registry import register

logger = logging.getLogger(__name__)


def validate_stack_endpoint_signature(cls_name: str, name: str, method: Callable) -> None:
    try:
        sig = inspect.signature(method)
    except Exception as exc:
        raise TypeError(f"{cls_name}.{name} has an unsupported endpoint signature.") from exc

    params = list(sig.parameters.values())
    if not params or params[0].name != "self":
        raise TypeError(
            f"{cls_name}.{name} must declare `self` as its first parameter. "
            "Stack endpoint methods are context-style."
        )

    if params[0].kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
        raise TypeError(
            f"{cls_name}.{name} has invalid first parameter. "
            "Use `self` as a normal positional parameter."
        )

    for param in params[1:]:
        if param.name == "cls":
            raise TypeError(f"{cls_name}.{name} must not declare `cls`; use `self` context.")


def collect_stack_subclass_endpoints(
    cls: Type[Any],
    *,
    is_single_base_stack_table: Callable[[Type[Any]], bool],
    bootstrap_single_base_stack_table: Callable[[Type[Any]], None],
    template_capture_active: Callable[[], bool],
) -> None:
    cls._subclass_methods = {}
    cls._subclass_private_methods = {}
    cls._subclass_job_methods = {}
    cls._subclass_network_methods = {}
    if template_capture_active():
        return

    if is_single_base_stack_table(cls) and not template_capture_active():
        bootstrap_single_base_stack_table(cls)

    cls._surface_classes = []
    cls._config_cache = None
    cls._config_cache_prefix = None
    for base in cls.__mro__[1:]:
        inherited = getattr(base, "_subclass_methods", None)
        if isinstance(inherited, dict) and inherited:
            cls._subclass_methods.update(inherited)
        inherited_private = getattr(base, "_subclass_private_methods", None)
        if isinstance(inherited_private, dict) and inherited_private:
            cls._subclass_private_methods.update(inherited_private)
        inherited_jobs = getattr(base, "_subclass_job_methods", None)
        if isinstance(inherited_jobs, dict) and inherited_jobs:
            cls._subclass_job_methods.update(inherited_jobs)
        inherited_network_methods = getattr(base, "_subclass_network_methods", None)
        if isinstance(inherited_network_methods, dict) and inherited_network_methods:
            cls._subclass_network_methods.update(inherited_network_methods)
        if (
            cls._subclass_methods
            or cls._subclass_private_methods
            or cls._subclass_job_methods
            or cls._subclass_network_methods
        ):
            break

    from stackemic.vectors.embedded_sync import attach_embedded_sync_job

    attach_embedded_sync_job(cls)
    for name in list(vars(cls)):
        if name.startswith("_"):
            continue
        attr = vars(cls).get(name)
        raw = vars(cls).get(name)
        if isinstance(raw, (staticmethod, classmethod)):
            metadata = getattr(raw, "_http_metadata", None)
            watch_metadata = getattr(raw, "_stackemic_watch_metadata", None)
            job_metadata = getattr(raw, "_stackemic_job_metadata", None)
            network_metadata = getattr(raw, "_stackemic_network_metadata", None)
            if metadata is None and hasattr(raw, "__func__"):
                metadata = getattr(raw.__func__, "_http_metadata", None)
                watch_metadata = getattr(raw.__func__, "_stackemic_watch_metadata", None)
                job_metadata = getattr(raw.__func__, "_stackemic_job_metadata", None)
                network_metadata = getattr(raw.__func__, "_stackemic_network_metadata", None)
            if metadata or watch_metadata or job_metadata or network_metadata:
                raise TypeError(
                    f"{cls.__name__}.{name} uses unsupported descriptor style for stack operations."
                )
            continue

        if attr is None or not callable(attr):
            continue
        metadata = getattr(attr, "_http_metadata", None)
        if getattr(endpoint_original(attr), "_stackemic_stream", False) and not metadata:
            raise TypeError("@STREAM requires an HTTP endpoint decorator.")
        declared = declared_kind(cls.__name__, name, attr)
        kind, kind_metadata = declared if declared is not None else (None, None)
        watch_metadata = kind_metadata if kind == "watch" else None
        job_metadata = kind_metadata if kind == "job" else None
        network_metadata = kind_metadata if kind == "network" else None
        method = endpoint_original(attr)
        if isinstance(method, (staticmethod, classmethod)):
            raise TypeError(
                f"{cls.__name__}.{name} uses unsupported descriptor style for stack operations."
            )
        if watch_metadata:
            validate_stack_endpoint_signature(cls.__name__, name, method)
            if not isinstance(raw, EndpointMethod):
                setattr(cls, name, EndpointMethod(method))
            cls._subclass_private_methods[name] = {
                "method_name": name,
                "type_info": endpoint_type_info(cls, method),
                "original_method": method,
                "metadata": {"watchers": dict(watch_metadata["watchers"])},
            }
            continue
        if job_metadata:
            validate_stack_endpoint_signature(cls.__name__, name, method)
            if inspect.isasyncgenfunction(method) or not inspect.iscoroutinefunction(method):
                raise TypeError(f"{cls.__name__}.{name} must be an async coroutine job handler.")
            if not isinstance(raw, JobMethod):
                setattr(cls, name, JobMethod(method))
            cls._subclass_job_methods[name] = {
                "method_name": name,
                "type_info": endpoint_type_info(cls, method),
                "original_method": method,
                "metadata": dict(job_metadata),
            }
            continue
        if network_metadata:
            validate_stack_endpoint_signature(cls.__name__, name, method)
            if inspect.isasyncgenfunction(method) or not inspect.iscoroutinefunction(method):
                raise TypeError(
                    f"{cls.__name__}.{name} must be an async coroutine network task handler."
                )
            if not isinstance(raw, NetworkMethod):
                setattr(cls, name, NetworkMethod(method))
            cls._subclass_network_methods[name] = {
                "method_name": name,
                "type_info": endpoint_type_info(cls, method),
                "original_method": method,
                "metadata": dict(network_metadata),
            }
            continue
        if not metadata:
            name_lower = name.lower()
            if name_lower not in ROOT_VERBS:
                if is_private_function(raw):
                    validate_stack_endpoint_signature(cls.__name__, name, method)
                    if not isinstance(raw, EndpointMethod):
                        setattr(cls, name, EndpointMethod(method))
                    cls._subclass_private_methods[name] = {
                        "method_name": name,
                        "type_info": endpoint_type_info(cls, method),
                        "original_method": method,
                        "metadata": {},
                    }
                continue
            verb_map = {
                "get": "GET",
                "post": "POST",
                "put": "PUT",
                "patch": "PATCH",
                "delete": "DELETE",
            }
            metadata = {
                "method": verb_map.get(name_lower, "GET"),
                "route": "",
                "is_async": endpoint_is_async(method),
                "stream": False,
                "autostart": (),
                "autostart_scope": "application",
                "cache_ttl": None,
                "max_body_bytes": None,
                "policies": {"validation": {"enabled": True}},
            }
        if isinstance(attr, (staticmethod, classmethod)):
            raise TypeError(
                f"{cls.__name__}.{name} uses unsupported descriptor style for stack endpoints."
            )

        validate_stack_endpoint_signature(cls.__name__, name, method)
        route = metadata.get("route")
        path_params = list(path_parameter_names(route))
        type_info = endpoint_type_info(cls, method)

        if not isinstance(raw, EndpointMethod):
            setattr(cls, name, EndpointMethod(method))

        cls._subclass_methods[name] = {
            "http_method": metadata.get("method", "GET"),
            "route": route,
            "method_name": name,
            "is_async": endpoint_is_async(method),
            "stream": metadata.get("stream", False),
            "autostart": tuple(metadata.get("autostart", ()) or ()),
            "autostart_scope": str(metadata.get("autostart_scope", "application")),
            "cache_ttl": metadata.get("cache_ttl"),
            "max_body_bytes": metadata.get("max_body_bytes"),
            "websocket_message_schema": metadata.get("websocket_message_schema"),
            "policies": metadata.get("policies", {}),
            "response_status": metadata.get("response_status"),
            "type_info": {
                "parameters": dict(type_info.parameters),
                "return_type": type_info.return_type,
                "return_type_str": (
                    str(type_info.return_type) if type_info.return_type is not None else "None"
                ),
                "type_specs": {
                    name: str(annotation) if annotation is not None else "Any"
                    for name, annotation in type_info.parameters.items()
                },
                "parameter_descriptions": dict(type_info.parameter_descriptions),
            },
            "original_method": method,
            "metadata": metadata,
            "path_params": path_params,
            "doc": merge_endpoint_doc(metadata.get("doc"), method),
        }

    if (
        cls._subclass_methods
        or cls._subclass_private_methods
        or cls._subclass_job_methods
        or cls._subclass_network_methods
    ):
        cls._config_cache = None
        cls._config_cache_prefix = None
        cls._latest_subclass = cls
        if not is_single_base_stack_table(cls):
            for base in cls.__mro__:
                if base is cls:
                    continue
                if hasattr(base, "_latest_subclass") and hasattr(base, "_factory_models"):
                    stack_base = cast(Any, base)
                    stack_base._latest_subclass = cls
                    stack_base._config_cache = None
                    stack_base._config_cache_prefix = None
                    if (
                        hasattr(stack_base, "_surface_classes")
                        and cls not in stack_base._surface_classes
                    ):
                        stack_base._surface_classes.append(cls)
                    base_signature = tuple(getattr(stack_base, "_signature", ()) or ())
                    if base_signature:
                        register(base_signature, cls)
                    break
        logger.debug(
            "Stack subclass %s adds endpoints=%s private=%s jobs=%s network=%s",
            cls.__name__,
            list(cls._subclass_methods),
            list(cls._subclass_private_methods),
            list(cls._subclass_job_methods),
            list(cls._subclass_network_methods),
        )


__all__ = [
    "collect_stack_subclass_endpoints",
    "validate_stack_endpoint_signature",
]
