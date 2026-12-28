"""Atomic publication of adapter surfaces onto the owning application."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

#: Owner attributes that adapter publication mutates. Each is snapshotted by
#: :func:`adapter_publication_transaction`; runtime call/session state is
#: deliberately absent from this list.
_PUBLICATION_ATTRS = (
    "outputs",
    "_adapter_applications",
    "_adapter_dynamic_mount_paths",
    "_adapter_mount_lifespan_ids",
    "_adapter_mount_lifespans",
)

_MISSING = object()


def _snapshot(container: Any) -> Any:
    if isinstance(container, dict):
        return dict(container)
    if isinstance(container, set):
        return set(container)
    if isinstance(container, list):
        return list(container)
    return None


def _restore(container: Any, snapshot: Any) -> None:
    if snapshot is None:
        return
    if isinstance(container, dict):
        container.clear()
        container.update(snapshot)
    elif isinstance(container, set):
        container.clear()
        container.update(snapshot)
    elif isinstance(container, list):
        container[:] = snapshot


@contextmanager
def adapter_publication_transaction(owner: Any) -> Iterator[None]:
    """Publish adapter state on ``owner`` atomically.

    Snapshots the owner's output and registration dictionaries, the primary
    host route list, the dynamic mount path/identity sets, and the
    mount-lifespan list, recording each attribute's original presence and
    container identity. On any publication exception, restores original
    references and contents, removes attributes that were newly introduced,
    and re-raises. Existing native targets are never disposed or replaced.
    """

    if owner is None:
        yield
        return

    primary_target = getattr(owner, "app", None)
    host_routes = getattr(primary_target, "routes", None)
    original_host_routes = host_routes if isinstance(host_routes, list) else None
    host_route_snapshot = list(original_host_routes) if original_host_routes is not None else None

    recorded: dict[str, tuple[bool, Any, Any]] = {}
    for name in _PUBLICATION_ATTRS:
        present = hasattr(owner, name)
        container = getattr(owner, name, None)
        recorded[name] = (present, container, _snapshot(container))
    try:
        yield
    except BaseException:
        for name, (present, container, snapshot) in recorded.items():
            current = getattr(owner, name, _MISSING)
            if not present:
                if current is not _MISSING:
                    delattr(owner, name)
                continue
            if current is not container:
                setattr(owner, name, container)
            _restore(container, snapshot)
        if original_host_routes is not None and host_route_snapshot is not None:
            current_routes = getattr(primary_target, "routes", None)
            if current_routes is not original_host_routes:
                setattr(primary_target, "routes", original_host_routes)
            original_host_routes[:] = host_route_snapshot
        raise


__all__ = ["adapter_publication_transaction"]
