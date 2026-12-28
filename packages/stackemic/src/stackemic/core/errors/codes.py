"""Shared internal error codes that must be visible below runtime."""

from __future__ import annotations

ARTIFACT_CACHE_MISSING = "artifact_cache_missing"
ARTIFACT_CACHE_INVALID_JSON = "artifact_cache_invalid_json"
ARTIFACT_CACHE_INVALID_SHAPE = "artifact_cache_invalid_shape"

__all__ = [
    "ARTIFACT_CACHE_INVALID_JSON",
    "ARTIFACT_CACHE_INVALID_SHAPE",
    "ARTIFACT_CACHE_MISSING",
]
