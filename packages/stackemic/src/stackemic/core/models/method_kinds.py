"""Method kinds of Stackemic model and Stack classes: the one owner of the kind rules."""

from __future__ import annotations

import inspect
from typing import Any, Mapping

from .decorators import EndpointMethod

ROOT_VERBS = frozenset({"get", "post", "put", "patch", "delete"})

# Each decorated kind and the metadata attribute that marks it.
KIND_ATTRIBUTES = (
    ("http", "_http_metadata"),
    ("watch", "_stackemic_watch_metadata"),
    ("job", "_stackemic_job_metadata"),
    ("network", "_stackemic_network_metadata"),
)


def declared_kind(owner_name: str, name: str, attr: Any) -> tuple[str, Mapping[str, Any]] | None:
    """Return the decorated kind of ``attr`` and its metadata, or ``None`` when undecorated."""
    found = [
        (kind, getattr(attr, attribute))
        for kind, attribute in KIND_ATTRIBUTES
        if getattr(attr, attribute, None) is not None
    ]
    if len(found) > 1:
        raise TypeError(f"{owner_name}.{name} must be exactly one of HTTP, watch, job, or network.")
    if not found:
        return None
    kind, metadata = found[0]
    if name in ROOT_VERBS and kind != "http":
        raise TypeError(
            f"{owner_name}.{name} is a reserved route name; use an HTTP decorator or no decorator."
        )
    return kind, metadata


def is_private_function(raw: Any) -> bool:
    """True for a class-body plain function or an undecorated ``EndpointMethod``."""
    if isinstance(raw, EndpointMethod):
        return all(getattr(raw, attribute, None) is None for _, attribute in KIND_ATTRIBUTES)
    return inspect.isfunction(raw)
