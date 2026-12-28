from __future__ import annotations

import os
from typing import Any

from stackemic.runtime.codegen.catalog.runtime_registry import validate_loopback_origin

from .app_lifecycle import (
    LifecycleContext,
    is_application_factory,
    load_app_attribute,
    load_app_with_lifecycle,
)

_MAX_WRAPPER_DEPTH = 8


def load_app_object(app_path: str, context: LifecycleContext | None = None) -> Any:
    return load_app_with_lifecycle(app_path, context=context)


def load_stackemic_instance(app_path: str) -> Any:
    """Import the application target and return its Stackemic instance.

    A middleware chain may wrap the application; the chain is followed through `app` until an
    application with `state.stackemic_instance` is found. A target that is itself the instance is
    returned as it is.
    """

    app_object = load_app_object(app_path)
    candidate = app_object
    for _ in range(_MAX_WRAPPER_DEPTH):
        instance = getattr(getattr(candidate, "state", None), "stackemic_instance", None)
        if instance is not None:
            return instance
        inner = getattr(candidate, "app", None)
        if inner is None or inner is candidate:
            break
        candidate = inner
    return app_object


def load_server_target(app_path: str, *, import_string: bool) -> tuple[Any, Any, bool]:
    """Return the loaded application, the uvicorn target, and its factory flag.

    Reload and worker processes import the application themselves, so uvicorn needs
    ``app_path`` for them and this process does not build the application.
    """

    if not import_string:
        app_obj = load_app_object(app_path)
        return app_obj, app_obj, False
    attribute = load_app_attribute(app_path)
    return attribute, app_path, is_application_factory(attribute)


def inject_runtime_origin(app_obj: Any, *, host: str, port: int) -> bool:
    runtime_origin = _loopback_origin(host, port)
    if runtime_origin is None:
        os.environ.pop("STACKEMIC_DEVTOOLS_ORIGIN", None)
    else:
        os.environ["STACKEMIC_DEVTOOLS_ORIGIN"] = runtime_origin
    stackemic_instance = getattr(getattr(app_obj, "state", None), "stackemic_instance", None)
    if stackemic_instance is None:
        return runtime_origin is not None
    setattr(stackemic_instance, "runtime_origin", runtime_origin)
    return runtime_origin is not None


def _loopback_origin(host: str, port: int) -> str | None:
    normalized = str(host).strip()
    if normalized == "::1":
        candidate = f"http://[::1]:{port}"
    else:
        candidate = f"http://{normalized}:{port}"
    return validate_loopback_origin(candidate)
