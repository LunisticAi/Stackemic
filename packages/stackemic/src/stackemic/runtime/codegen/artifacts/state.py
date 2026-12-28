from __future__ import annotations

import threading
import time
from typing import Literal

_RUNTIME_CACHE_LOCK = threading.Lock()
CacheKey = tuple[str, frozenset[str], str]
CacheClaim = tuple[int, int]
_RUNTIME_CACHE_STATE: dict[CacheKey, float] = {}
_RUNTIME_CACHE_PENDING: dict[CacheKey, CacheClaim] = {}
_RUNTIME_CACHE_EPOCH = 0
_RUNTIME_CACHE_CLAIM_ID = 0


def clear_runtime_cache() -> None:
    global _RUNTIME_CACHE_EPOCH
    with _RUNTIME_CACHE_LOCK:
        _RUNTIME_CACHE_EPOCH += 1
        _RUNTIME_CACHE_STATE.clear()
        _RUNTIME_CACHE_PENDING.clear()
    try:
        from stackemic.core.stacks.surface_registry import (
            get_registered_stacks as _get_stacks,
        )

        for stack_cls in _get_stacks():
            if hasattr(stack_cls, "invalidate_cache"):
                stack_cls.invalidate_cache()
    except Exception:
        pass


def is_cache_entry_pending(cache_key: CacheKey) -> bool:
    with _RUNTIME_CACHE_LOCK:
        return cache_key in _RUNTIME_CACHE_PENDING


def is_cache_throttled(cache_key: CacheKey, *, force: bool) -> bool:
    with _RUNTIME_CACHE_LOCK:
        return _is_cache_throttled(cache_key, force=force)


def claim_cache_entry(
    cache_key: CacheKey,
    *,
    force: bool,
) -> tuple[CacheClaim | None, Literal["already_refreshing", "throttled"] | None]:
    global _RUNTIME_CACHE_CLAIM_ID
    with _RUNTIME_CACHE_LOCK:
        if cache_key in _RUNTIME_CACHE_PENDING:
            return None, "already_refreshing"
        if _is_cache_throttled(cache_key, force=force):
            return None, "throttled"
        _RUNTIME_CACHE_CLAIM_ID += 1
        claim = (_RUNTIME_CACHE_EPOCH, _RUNTIME_CACHE_CLAIM_ID)
        _RUNTIME_CACHE_PENDING[cache_key] = claim
        return claim, None


def mark_cache_done(cache_key: CacheKey, claim: CacheClaim) -> bool:
    with _RUNTIME_CACHE_LOCK:
        if _RUNTIME_CACHE_PENDING.get(cache_key) != claim:
            return False
        if claim[0] != _RUNTIME_CACHE_EPOCH:
            return False
        _RUNTIME_CACHE_STATE[cache_key] = time.monotonic()
        return True


def release_cache_entry(cache_key: CacheKey, claim: CacheClaim) -> None:
    with _RUNTIME_CACHE_LOCK:
        if _RUNTIME_CACHE_PENDING.get(cache_key) == claim:
            del _RUNTIME_CACHE_PENDING[cache_key]


def _is_cache_throttled(cache_key: CacheKey, *, force: bool) -> bool:
    if force:
        return False
    last_update = _RUNTIME_CACHE_STATE.get(cache_key)
    return last_update is not None and (time.monotonic() - last_update) < 5.0


__all__ = [
    "_RUNTIME_CACHE_LOCK",
    "claim_cache_entry",
    "clear_runtime_cache",
    "is_cache_entry_pending",
    "is_cache_throttled",
    "mark_cache_done",
    "release_cache_entry",
]
