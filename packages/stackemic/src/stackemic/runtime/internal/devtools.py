"""Runtime devtools feature configuration and helper functions."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, List, Protocol, Set, Tuple, Type

from stackemic._threads import isolated_thread
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref

from ...core.stacks.stack import Stack as _CoreStack
from .identity import process_listens_on_origin, resolve_runtime_origin
from .installed_runtime import installed_runtime_origin, started_applications

logger = logging.getLogger(__name__)
_LOCK_TYPE = type(threading.Lock())


if TYPE_CHECKING:  # pragma: no cover

    class Stackemic(Protocol):
        name: str
        prefix: str
        project_key: str
        project_root: Path
        runtime_project_ref: Any
        config: Any
        _stacks: Iterable[Type]


def _resolve_runtime_models(stacks: Iterable[Type]) -> Tuple[List[Type], List[Type]]:
    def _runtime_model_target(stack_cls: Type) -> Type:
        if hasattr(stack_cls, "get_primary_basemodel"):
            try:
                primary = stack_cls.get_primary_basemodel()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                primary = None
            if isinstance(primary, type):
                return primary

        return stack_cls

    def _append_catalog_target(
        candidate: Any,
        *,
        seen: Set[Type],
        targets: List[Type],
    ) -> None:
        if not isinstance(candidate, type):
            return
        if candidate in seen:
            return
        seen.add(candidate)
        targets.append(candidate)

    def _extend_catalog_targets(
        candidate: Any,
        *,
        seen: Set[Type],
        targets: List[Type],
    ) -> None:
        if not isinstance(candidate, type):
            return

        _append_catalog_target(candidate, seen=seen, targets=targets)

        if hasattr(candidate, "get_primary_basemodel"):
            try:
                primary = candidate.get_primary_basemodel()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                primary = None
            _append_catalog_target(primary, seen=seen, targets=targets)

        if hasattr(candidate, "get_models"):
            try:
                models = candidate.get_models() or ()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                models = ()
            for model in models:
                _append_catalog_target(model, seen=seen, targets=targets)

        if hasattr(candidate, "get_ingested_models"):
            try:
                ingested = candidate.get_ingested_models() or ()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                ingested = ()
            for model in ingested:
                _append_catalog_target(model, seen=seen, targets=targets)

        if hasattr(candidate, "get_injected_models"):
            try:
                injected = candidate.get_injected_models() or {}
            except (AttributeError, RuntimeError, TypeError, ValueError):
                injected = {}
            if isinstance(injected, dict):
                for model in injected.values():
                    _append_catalog_target(model, seen=seen, targets=targets)

    runtime_models: List[Type] = []
    runtime_stacks: List[Type] = []
    seen_targets: Set[Type] = set()
    seen_stacks: Set[Type] = set()
    for stack_cls in list(stacks):
        if not isinstance(stack_cls, type):
            continue
        runtime_stacks.append(stack_cls)
        if stack_cls in seen_stacks:
            continue
        seen_stacks.add(stack_cls)
        target = _runtime_model_target(stack_cls)
        if target in seen_targets:
            continue
        seen_targets.add(target)
        runtime_models.append(target)

    catalog_targets: List[Type] = []
    seen_catalog_targets: Set[Type] = set()
    for target in [*runtime_models, *runtime_stacks]:
        _extend_catalog_targets(target, seen=seen_catalog_targets, targets=catalog_targets)

    return runtime_models, catalog_targets


def _refresh_runtime_cache(
    instance: "Stackemic",
    *,
    _visited: set[int] | None = None,
) -> None:
    visited = _visited if _visited is not None else set()
    instance_id = id(instance)
    if instance_id in visited:
        raise RuntimeError("Stackemic application composition contains a cycle.")
    visited.add(instance_id)
    try:
        for contribution in getattr(instance, "_application_contributions", ()):
            if getattr(contribution, "mode", None) == "preserve":
                _refresh_runtime_cache(contribution.source, _visited=visited)

        _refresh_instance_runtime_cache(instance)
    finally:
        visited.remove(instance_id)


def _refresh_instance_runtime_cache(instance: "Stackemic") -> None:
    runtime_project_ref: Any = getattr(instance, "runtime_project_ref", None)
    if runtime_project_ref is None:
        project_root = instance.project_root or Path.cwd().resolve()
        runtime_project_ref = build_runtime_project_ref(
            project_key=instance.project_key,
            project_root=project_root,
        )
        instance.runtime_project_ref = runtime_project_ref
    if os.getenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "").strip() == "1":
        return

    runtime_models, catalog_targets = _resolve_runtime_models(instance._stacks)
    from stackemic.runtime.codegen.artifacts.cache import ensure_runtime_cache

    ensure_runtime_cache(
        _CoreStack,
        runtime_models,
        project_key=runtime_project_ref.key,
        project_root=runtime_project_ref.project_root,
        base_url=instance.prefix,
        force=True,
        config_graph=instance.config,
        mapping_targets=catalog_targets,
        stack_targets=list(instance._stacks),
        runtime_instance=instance,
    )


def is_loopback_request(request: Any) -> bool:
    """
    Return True when request is local-loopback.

    Use request.client when available; as a fallback, read ``client.host`` from
    the ASGI scope.
    """

    raw_client = getattr(request, "client", None)
    host = getattr(raw_client, "host", None)
    if isinstance(host, str) and host:
        host = host.strip().lower()
        return host in {"127.0.0.1", "localhost", "::1", "testserver", "testclient"}

    try:
        scope = getattr(request, "scope", {})
        client = scope.get("client") if isinstance(scope, dict) else None
        if isinstance(client, (tuple, list)) and len(client) >= 1:
            client_host = str(client[0]).strip().lower()
            return client_host in {"127.0.0.1", "localhost", "::1", "testserver", "testclient"}
    except (KeyError, TypeError, IndexError):
        return False

    return False


def _runtime_tools_enabled(instance: "Stackemic") -> bool:
    return bool(getattr(getattr(instance, "runtime_tools", None), "devtools", False))


def initialize_runtime_tools(instance: "Stackemic") -> None:
    """Initialize runtime devtools side-effects when enabled."""

    if not _runtime_tools_enabled(instance):
        return
    _refresh_runtime_cache(instance)


def refresh_runtime_artifacts(instance: "Stackemic") -> None:
    """Regenerate runtime artifacts from current stack state."""

    if not _runtime_tools_enabled(instance):
        return
    _refresh_runtime_cache(instance)


def register_runtime_instance(instance: "Stackemic") -> bool:
    if not _runtime_tools_enabled(instance):
        return False
    if os.getenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "").strip() == "1":
        return False
    if instance.runtime_project_ref is None:
        return False

    try:
        from stackemic.runtime.codegen.catalog.runtime_registry import (
            register_runtime_instance as _register_runtime_instance,
        )

        origin = installed_runtime_origin() or _listening_origin(instance)
        if origin is None:
            return False

        _register_runtime_instance(
            project_key=instance.runtime_project_ref.key,
            app_name=instance.name,
            project_root=str(instance.runtime_project_ref.project_root),
            origin=origin,
            pid=os.getpid(),
            db_url=str(getattr(instance, "database_url", "") or "").strip() or None,
        )
        _delete_dead_records(instance.runtime_project_ref.key)
        return True
    except (RuntimeError, ValueError, TypeError, OSError) as exc:
        logger.warning(
            "Runtime registration failed for %s: %s: %s",
            installed_runtime_origin() or "the detected origin",
            type(exc).__name__,
            exc,
            extra={
                "runtime_origin": str(getattr(instance, "runtime_origin", "") or ""),
                "project_key": str(
                    getattr(getattr(instance, "runtime_project_ref", None), "key", "") or ""
                ),
                "exception_type": type(exc).__name__,
            },
            exc_info=True,
        )
        return False


def _listening_origin(instance: "Stackemic") -> str | None:
    """The origin of a process that no installed runtime owns, once it listens there."""

    from stackemic.runtime.codegen.catalog.runtime_registry import validate_loopback_origin

    explicit_origin = getattr(instance, "runtime_origin", None)
    if explicit_origin and validate_loopback_origin(str(explicit_origin)) is None:
        return None
    origin = resolve_runtime_origin(explicit_origin)
    return origin if process_listens_on_origin(origin) else None


def _delete_dead_records(project_key: str) -> None:
    from stackemic.runtime.codegen.catalog.runtime_registry import delete_dead_runtime_instances

    try:
        import psutil
    except ImportError:  # the core does not require psutil
        return
    delete_dead_runtime_instances(project_key, is_alive=psutil.pid_exists)


def register_installed_runtime() -> None:
    """Register every application of this installed runtime, once its server listens."""

    for instance in started_applications():
        register_runtime_instance(instance)


def unregister_installed_runtime() -> None:
    """Delete the records of this installed runtime when it stops."""

    from stackemic.runtime.codegen.catalog.runtime_registry import (
        build_runtime_instance_id,
        delete_runtime_instance,
    )

    for instance in started_applications():
        if instance.runtime_project_ref is not None:
            key = instance.runtime_project_ref.key
            delete_runtime_instance(key, build_runtime_instance_id(key, os.getpid()))


def schedule_runtime_registration_retry(instance: "Stackemic") -> None:
    if not _runtime_tools_enabled(instance):
        return
    if os.getenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "").strip() == "1":
        return
    if instance.runtime_project_ref is None:
        return

    lock = getattr(instance, "_runtime_registration_retry_lock", None)
    if not isinstance(lock, _LOCK_TYPE):
        lock = threading.Lock()
    setattr(instance, "_runtime_registration_retry_lock", lock)

    with lock:
        active = bool(getattr(instance, "_runtime_registration_retry_active", False))
        if active:
            return
        setattr(instance, "_runtime_registration_retry_active", True)

    state = getattr(instance, "runtime_state", None)

    def _retry() -> None:
        try:
            for _attempt in range(40):
                # A stopped application must not register itself for a later one.
                if state is not None and not state.lifespan_active:
                    return
                if register_runtime_instance(instance):
                    return
                time.sleep(0.1)
        finally:
            with lock:
                setattr(instance, "_runtime_registration_retry_active", False)

    isolated_thread(_retry, name="stackemic-runtime-registration").start()


__all__ = [
    "is_loopback_request",
    "initialize_runtime_tools",
    "register_installed_runtime",
    "refresh_runtime_artifacts",
    "register_runtime_instance",
    "schedule_runtime_registration_retry",
    "unregister_installed_runtime",
]
