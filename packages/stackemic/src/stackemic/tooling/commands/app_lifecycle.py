from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable

from .loader import import_project_module

LIFECYCLE_KWARGS = frozenset(
    {
        "mode",
        "project_root",
        "workspace_path",
        "database_path",
        "cache_dir",
        "service_home",
        "runtime_origin",
    }
)


@dataclass
class LifecycleContext:
    mode: str | None = None
    project_root: str | None = None
    workspace_path: str | None = None
    database_path: str | None = None
    cache_dir: str | None = None
    service_home: str | None = None
    runtime_origin: str | None = None


def load_app_attribute(app_path: str) -> Any:
    """Import the attribute named by ``module:attribute``, without calling it."""

    if ":" not in app_path:
        raise ValueError(f"Invalid app path '{app_path}'. Expected format module:attribute.")
    module_name, _, attr_name = app_path.partition(":")
    module = import_project_module(module_name)
    if not hasattr(module, attr_name):
        raise ValueError(f"App attribute '{attr_name}' not found in module '{module_name}'.")
    return getattr(module, attr_name)


def is_application_factory(value: Any) -> bool:
    """Return whether ``value`` builds an application, and is not one already."""

    return callable(value) and not _is_app_object(value) and not _is_asgi_application(value)


def load_app_with_lifecycle(
    app_path: str,
    context: LifecycleContext | None = None,
    surface: str | None = None,
) -> Any:
    attr = load_app_attribute(app_path)

    if is_application_factory(attr):
        attr = _invoke_factory(attr, context)

    if surface == "mcp":
        if not hasattr(attr, "mcp"):
            raise ValueError(f"Stackemic app '{app_path}' does not expose an mcp facade.")
    elif surface == "asgi":
        if not hasattr(attr, "app") and not callable(attr):
            raise ValueError(f"App at '{app_path}' is not ASGI-callable and does not expose .app.")

    return attr


def _is_app_object(obj: Any) -> bool:
    return hasattr(obj, "app") and hasattr(obj, "outputs")


def _is_asgi_application(obj: Any) -> bool:
    """Return whether ``obj`` takes ``(scope, receive, send)``, which no factory does."""

    if inspect.isclass(obj):
        return False
    try:
        parameters = inspect.signature(obj).parameters.values()
    except (TypeError, ValueError):
        return False
    required = [
        parameter.name
        for parameter in parameters
        if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
        and parameter.default is parameter.empty
    ]
    return len(required) == 3 and not LIFECYCLE_KWARGS.intersection(required)


def _invoke_factory(
    factory: Callable[..., Any],
    context: LifecycleContext | None,
) -> Any:
    if context is None:
        return factory()

    try:
        sig = inspect.signature(factory)
    except (ValueError, TypeError):
        return factory()

    provided = {
        k: v
        for k, v in {
            "mode": context.mode,
            "project_root": context.project_root,
            "workspace_path": context.workspace_path,
            "database_path": context.database_path,
            "cache_dir": context.cache_dir,
            "service_home": context.service_home,
            "runtime_origin": context.runtime_origin,
        }.items()
        if v is not None
    }

    accepted: dict[str, Any] = {}
    for param_name, param in sig.parameters.items():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            accepted = dict(provided)
            break
        if param_name in LIFECYCLE_KWARGS and param_name in provided:
            accepted[param_name] = provided[param_name]

    if provided and not accepted:
        provided_keys = ", ".join(sorted(provided))
        raise TypeError(
            f"Factory {factory} accepts no lifecycle kwargs "
            f"but lifecycle context was provided ({provided_keys}). "
            f"Supported kwargs: {', '.join(sorted(LIFECYCLE_KWARGS))}."
        )

    return factory(**accepted)


__all__ = [
    "LIFECYCLE_KWARGS",
    "LifecycleContext",
    "is_application_factory",
    "load_app_attribute",
    "load_app_with_lifecycle",
]
